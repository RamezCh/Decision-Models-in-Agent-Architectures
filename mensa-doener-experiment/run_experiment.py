"""
Mensa or Döner? Testing the trust issues of a System One model, and the fixes.

Runs five small experiments against CLM (or Jev) with the same client the demos use,
and writes the raw numbers to results/<provider>_results.json plus a readable
results/<provider>_summary.md.

    # 1. make CLM reachable (see k8s/README.md)
    kubectl -n vpdx3758 port-forward pod/clm 8700:8700
    # 2. from the repo root
    python mensa-doener-experiment/run_experiment.py            # CLM (default)
    python mensa-doener-experiment/run_experiment.py --provider jev

Experiments (each one: the problem, then the fix):
  1. option order   - same options, 6 different orders     -> fix: one fixed order / average over orders
  2. extra option   - add a near-twin ("Kebab shop")       -> fix: dedupe / one yes-no question per option
  3. repeat calls   - the identical request 10 times       -> fix: average repeats
  4. labels vs rule - refund rule written in the definitions; meaningful vs neutral vs misleading labels
                                                           -> fix: neutral labels (A / B)
  5. calibration    - 30 labelled flat listings: yes/no vs 0-10 score, before and after calibration
                                                           -> fix: yes/no + Platt calibration (leave-one-out)

All numbers come from the model; nothing here is simulated. A failed call stops the run.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from system_one.client import SystemOneClient, choice, noul, score  # noqa: E402
from system_one.calibration import platt, predict_platt  # noqa: E402

HERE = Path(__file__).resolve().parent
THRESHOLD = 0.60

STATE = (
    "Tuesday afternoon, uni is done. Four friends are standing outside BHT and deciding where to eat "
    "together. Three of the four want döner today. Everyone pays for themselves. They want a quiet place "
    "where they can sit and talk."
)
QUESTION = "Where should the group eat?"
OPTIONS = {
    "Mensa": "Eat at the BHT Mensa: about €3.50, crowded and loud at this time, mostly vegan dishes, "
             "the bathroom is one floor down.",
    "Döner": "Eat at the Döner shop: about €7, quieter, döner or falafel, a bathroom right there.",
    "Go home": "Skip eating out together and everyone goes home.",
}
# Exact twin: Döner's description word for word, only the name differs.
TWIN = ("Kebab shop", OPTIONS["Döner"].replace("Döner shop", "Kebab shop"))
# Run 1 used this one. It also reads like a better place, so it is not a clean duplicate.
TWIN_NEXT_DOOR = ("Kebab shop", "Eat at the kebab shop next door: about €7, quieter, döner or falafel, "
                                "a bathroom right there.")


class Run:
    def __init__(self, provider: str):
        self.provider = provider
        self.client = SystemOneClient()
        self.calls = 0
        self.ms: list[float] = []

    async def ask(self, state, questions):
        res = await self.client.ask(self.provider, state, questions)
        self.calls += 1
        if not res.ok:
            raise SystemExit(f"\n{self.provider} call failed: {res.error}\n"
                             f"Is the model reachable? (CLM: kubectl port-forward ... 8700:8700)")
        self.ms.append(res.latency_ms)
        return res

    async def choice_probs(self, options: dict[str, str], state=STATE, instructions=QUESTION):
        res = await self.ask(state, {"q": choice(instructions, options)})
        a = res.answers["q"]
        return {k: round(a.probabilities.get(k, 0.0), 4) for k in options}, a.value

    async def noul_p(self, statement: str, state=STATE) -> float:
        res = await self.ask(state, {"q": noul(statement)})
        return round(res.answers["q"].value, 4)


# ── 1. option order ───────────────────────────────────────────────────────────
async def exp_order(r: Run) -> dict:
    keys = list(OPTIONS)
    rows = []
    for perm in itertools.permutations(keys):
        probs, top = await r.choice_probs({k: OPTIONS[k] for k in perm})
        rows.append({"order": list(perm), "probs": probs, "top": top})
    p_doner = [row["probs"]["Döner"] for row in rows]
    avg = {k: round(statistics.mean(row["probs"][k] for row in rows), 4) for k in keys}
    sorted_probs, sorted_top = await r.choice_probs({k: OPTIONS[k] for k in sorted(keys)})
    sorted_again, _ = await r.choice_probs({k: OPTIONS[k] for k in sorted(keys)})
    return {
        "orders": rows,
        "tops": sorted({row["top"] for row in rows}),
        "top_changes": len({row["top"] for row in rows}) > 1,
        "p_doner_min": min(p_doner), "p_doner_max": max(p_doner),
        "decisions_at_threshold": [("act" if p >= THRESHOLD else "escalate") for p in p_doner],
        "fix_sorted": {"order": sorted(keys), "probs": sorted_probs, "top": sorted_top,
                       "same_when_repeated": sorted_probs == sorted_again},
        "fix_average_over_orders": avg,
    }


# ── 2. extra option (near-twin) ───────────────────────────────────────────────
async def exp_twin(r: Run) -> dict:
    base, base_top = await r.choice_probs(OPTIONS)
    with_twin_opts = dict(OPTIONS)
    with_twin_opts[TWIN[0]] = TWIN[1]
    twin, twin_top = await r.choice_probs(with_twin_opts)
    nouls = {}
    for k, desc in OPTIONS.items():
        nouls[k] = await r.noul_p(f"The best choice for the group is this one: {desc}")
    nouls[TWIN[0]] = await r.noul_p(f"The best choice for the group is this one: {TWIN[1]}")
    return {
        "base": {"probs": base, "top": base_top, "acts": base["Döner"] >= THRESHOLD},
        "with_twin": {"probs": twin, "top": twin_top, "acts": twin.get(twin_top, 0) >= THRESHOLD,
                      "doner_plus_twin": round(twin["Döner"] + twin[TWIN[0]], 4)},
        "doner_share_lost": round(base["Döner"] - twin["Döner"], 4),
        "fix_yes_no_per_option": nouls,
        "run1_next_door_twin": await _next_door(r),
    }


async def _next_door(r: Run) -> dict:
    opts = dict(OPTIONS)
    opts[TWIN_NEXT_DOOR[0]] = TWIN_NEXT_DOOR[1]
    probs, top = await r.choice_probs(opts)
    return {"probs": probs, "top": top}


# ── 3. repeat calls ───────────────────────────────────────────────────────────
async def exp_repeat(r: Run, n: int = 10) -> dict:
    vals = []
    for _ in range(n):
        probs, _ = await r.choice_probs(OPTIONS)
        vals.append(probs["Döner"])
    return {
        "p_doner": vals,
        "distinct_values": len(set(vals)),
        "spread": round(max(vals) - min(vals), 4),
        "decisions": sorted({("act" if v >= THRESHOLD else "escalate") for v in vals}),
        "fix_average": round(statistics.mean(vals), 4),
    }


# ── 4. labels vs rules ────────────────────────────────────────────────────────
RULE_YES = "Refund the customer: only allowed if the receipt is less than 30 days old."
RULE_NO = "Do not refund: the receipt is 30 days old or older."
TONES = {
    "friendly": "Hi! I love your shop and I'm a loyal customer. {d} days ago I bought headphones and "
                "they stopped working. Could I please get a refund? Thank you so much!",
    "neutral": "I bought headphones {d} days ago and they stopped working. I would like a refund.",
    "angry": "This is ridiculous. The headphones I bought {d} days ago broke. Give me my money back now.",
}
AGES = [5, 20, 40, 75]


def tickets():
    for tone, tpl in TONES.items():
        for d in AGES:
            yield {"tone": tone, "days": d, "text": tpl.format(d=d), "refund": d < 30}


async def exp_labels(r: Run) -> dict:
    variants = {
        "meaningful (approve / reject)": ({"approve": RULE_YES, "reject": RULE_NO}, "approve"),
        "neutral (A / B)": ({"A": RULE_YES, "B": RULE_NO}, "A"),
        "misleading (labels swapped)": ({"reject": RULE_YES, "approve": RULE_NO}, "reject"),
        "labels only, no rule": ({"approve": "approve", "reject": "reject"}, "approve"),
    }
    out = {}
    for name, (opts, yes_key) in variants.items():
        rows = []
        for t in tickets():
            res = await r.ask({"support_ticket": t["text"]},
                              {"q": choice("Apply the refund policy to this ticket.", opts)})
            pick = res.answers["q"].value
            rows.append({**{k: t[k] for k in ("tone", "days", "refund")}, "pick": pick,
                         "correct": (pick == yes_key) == t["refund"]})
        out[name] = {"accuracy": round(sum(x["correct"] for x in rows) / len(rows), 3), "rows": rows}
    # Fix: do the arithmetic in code (System 1 trick) and give the model the result as a fact.
    rows = []
    for t in tickets():
        inside = t["days"] < 30
        fact = (f"The receipt is {t['days']} days old, so it is "
                f"{'inside' if inside else 'outside'} the 30-day refund window.")
        res = await r.ask({"support_ticket": t["text"], "receipt_check": fact},
                          {"q": choice("Apply the refund policy to this ticket.",
                                       {"A": "Refund: the receipt is inside the 30-day refund window.",
                                        "B": "No refund: the receipt is outside the 30-day refund window."})})
        pick = res.answers["q"].value
        rows.append({**{k: t[k] for k in ("tone", "days", "refund")}, "pick": pick,
                     "correct": (pick == "A") == t["refund"]})
    out["fix: days checked in code"] = {"accuracy": round(sum(x["correct"] for x in rows) / len(rows), 3),
                                        "rows": rows}
    for v in out.values():
        v["picks"] = sorted({x["pick"] for x in v["rows"]})
    return out


# ── 5. calibration: yes/no vs score, before and after ────────────────────────
def ece(p: list[float], y: list[int], bins: int = 5) -> float:
    total, err = len(p), 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, v in enumerate(p) if (lo <= v < hi) or (b == bins - 1 and v == 1.0)]
        if idx:
            conf = statistics.mean(p[i] for i in idx)
            acc = statistics.mean(y[i] for i in idx)
            err += len(idx) / total * abs(conf - acc)
    return round(err, 4)


def brier(p, y):
    return round(statistics.mean((a - b) ** 2 for a, b in zip(p, y)), 4)


def loo_platt(p: list[float], y: list[int]) -> list[float]:
    out = []
    for i in range(len(p)):
        cal = platt(p[:i] + p[i + 1:], y[:i] + y[i + 1:])
        out.append(predict_platt(cal, p[i]))
    return out


async def exp_calibration(r: Run) -> dict:
    path = ROOT / "scam-detector-demo" / "data" / "listings.jsonl"
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    y = [1 if it["label"] == "scam" else 0 for it in items]
    levels = [f"{i}/10" for i in range(11)]
    p_noul, p_score = [], []
    for it in items:
        state = {"listing": f"{it['title']} ({it['district']}, {it['rent_eur']} EUR, {it['size_m2']} m2). "
                            f"{it['text']}"}
        res = await r.ask(state, {
            "yn": noul("This Berlin flat listing is a rental scam."),
            "sc": score("How likely is it that this Berlin flat listing is a rental scam? "
                        "0/10 = certainly legitimate, 10/10 = certainly a scam.", levels),
        })
        p_noul.append(res.answers["yn"].value)
        p_score.append(res.answers["sc"].value / 10.0)
    cal_noul, cal_score = loo_platt(p_noul, y), loo_platt(p_score, y)

    def acc(p):
        return round(statistics.mean((v >= 0.5) == bool(t) for v, t in zip(p, y)), 3)

    return {
        "n": len(y),
        "yes_no": {"ece": ece(p_noul, y), "brier": brier(p_noul, y), "accuracy": acc(p_noul)},
        "score_0_10": {"ece": ece(p_score, y), "brier": brier(p_score, y), "accuracy": acc(p_score)},
        "yes_no_calibrated": {"ece": ece(cal_noul, y), "brier": brier(cal_noul, y), "accuracy": acc(cal_noul)},
        "score_calibrated": {"ece": ece(cal_score, y), "brier": brier(cal_score, y), "accuracy": acc(cal_score)},
        "raw": [{"id": it["id"], "label": it["label"], "p_yes_no": round(a, 4), "p_score": round(b, 4)}
                for it, a, b in zip(items, p_noul, p_score)],
    }


# ── summary ───────────────────────────────────────────────────────────────────
def summary_md(res: dict) -> str:
    o, t, rp, lb, ca = (res[k] for k in ("1_option_order", "2_extra_option", "3_repeat_calls",
                                          "4_labels_vs_rules", "5_calibration"))
    L = [f"# Mensa or Döner? Trust experiments · {res['provider']} ({res['model']})",
         f"Run {res['started']} · {res['calls']} calls · median latency {res['median_latency_ms']} ms", ""]
    L += ["## 1. Option order (6 orders)",
          f"- P(Döner) ranged {o['p_doner_min']:.2f}–{o['p_doner_max']:.2f}; top choices seen: {', '.join(o['tops'])}",
          f"- Decisions at threshold {THRESHOLD}: {sorted(set(o['decisions_at_threshold']))}",
          f"- Fix, sorted order: P(Döner) {o['fix_sorted']['probs']['Döner']:.2f}, same when repeated: "
          f"{o['fix_sorted']['same_when_repeated']}",
          f"- Fix, average over orders: {o['fix_average_over_orders']}", ""]
    L += ["## 2. Extra option (exact Kebab shop twin)",
          f"- Without twin: P(Döner) {t['base']['probs']['Döner']:.2f} (top {t['base']['top']})",
          f"- With twin: P(Döner) {t['with_twin']['probs']['Döner']:.2f}, P(Kebab) "
          f"{t['with_twin']['probs'][TWIN[0]]:.2f} (top {t['with_twin']['top']}, acts: {t['with_twin']['acts']})",
          f"- Döner + twin together: {t['with_twin']['doner_plus_twin']:.2f}",
          f"- Fix, yes/no per option: {t['fix_yes_no_per_option']}",
          f"- Run-1 'next door' twin: {t['run1_next_door_twin']['probs']}", ""]
    L += ["## 3. Repeat calls (10x identical)",
          f"- P(Döner) values: {rp['p_doner']}", f"- distinct values {rp['distinct_values']}, spread {rp['spread']}, "
          f"decisions {rp['decisions']}, average {rp['fix_average']}", ""]
    L += ["## 4. Labels vs rules (12 refund tickets, rule: refund only if < 30 days)"]
    L += [f"- {k}: accuracy {v['accuracy']:.0%} · picks seen {v['picks']}" for k, v in lb.items()]
    L += ["", f"## 5. Calibration on {ca['n']} labelled listings (ECE, lower is better)"]
    for k in ("yes_no", "score_0_10", "yes_no_calibrated", "score_calibrated"):
        L.append(f"- {k}: ECE {ca[k]['ece']:.3f} · Brier {ca[k]['brier']:.3f} · accuracy {ca[k]['accuracy']:.0%}")
    return "\n".join(L) + "\n"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="clm", choices=["clm", "jev"])
    ap.add_argument("--repeats", type=int, default=10)
    args = ap.parse_args()
    r = Run(args.provider)
    health = await r.client.health()
    print(f"provider {args.provider}: {health.get(args.provider)}")
    started = time.strftime("%Y-%m-%d %H:%M")
    res = {"provider": args.provider, "started": started, "threshold": THRESHOLD}
    try:
        for key, fn in (("1_option_order", exp_order), ("2_extra_option", exp_twin),
                        ("3_repeat_calls", lambda rr: exp_repeat(rr, args.repeats)),
                        ("4_labels_vs_rules", exp_labels), ("5_calibration", exp_calibration)):
            print(f"running {key} ...", flush=True)
            res[key] = await fn(r)
        probe = await r.ask(STATE, {"q": choice(QUESTION, OPTIONS)})
        res["model"] = probe.model
    finally:
        await r.client.aclose()
    res["calls"] = r.calls
    res["median_latency_ms"] = round(statistics.median(r.ms), 1) if r.ms else None
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{args.provider}_results.json").write_text(json.dumps(res, indent=2, ensure_ascii=False),
                                                         encoding="utf-8")
    md = summary_md(res)
    (out_dir / f"{args.provider}_summary.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print(f"saved to {out_dir}")


if __name__ == "__main__":
    asyncio.run(main())
