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


# ── 6. System 1 trick: five small questions, weighted sum in code ────────────
SUBQUESTIONS = [  # (key, question, weight in %)
    ("taste", "Which place has food that tastes better to this group today?", 30),
    ("price", "Which place is cheaper?", 20),
    ("quiet", "Which place is quieter?", 25),
    ("seating", "Which place has better seating to sit together and talk?", 15),
    ("bathroom", "At which place is the bathroom closer?", 10),
]
PAIR = {k: OPTIONS[k] for k in ("Mensa", "Döner")}


async def exp_trick(r: Run) -> dict:
    rows, ms = [], []
    for key, q, w in SUBQUESTIONS:
        n_before = len(r.ms)
        probs, top = await r.choice_probs(PAIR, instructions=q)
        ms.append(r.ms[n_before])
        rows.append({"key": key, "question": q, "weight": w, "probs": probs, "top": top,
                     "latency_ms": round(r.ms[n_before], 1)})
    total = {k: round(sum(row["weight"] * row["probs"][k] for row in rows) / 100, 4) for k in PAIR}
    single, single_top = await r.choice_probs(PAIR)
    return {"subquestions": rows, "weighted_total": total,
            "winner": max(total, key=total.get),
            "total_latency_ms": round(sum(ms), 1),
            "single_question_two_options": {"probs": single, "top": single_top}}


def trick_md(t: dict) -> str:
    L = ["## 6. System 1 trick (5 small questions, weighted in code)"]
    for row in t["subquestions"]:
        L.append(f"- {row['key']} ({row['weight']}%): Mensa {row['probs']['Mensa']:.2f} · "
                 f"Döner {row['probs']['Döner']:.2f} · {row['latency_ms']} ms")
    L.append(f"- weighted total: Mensa {t['weighted_total']['Mensa']:.2f} · Döner {t['weighted_total']['Döner']:.2f}"
             f" → {t['winner']} · 5 calls in {t['total_latency_ms']} ms")
    s = t["single_question_two_options"]["probs"]
    L.append(f"- for comparison, one big question with the same two options: Mensa {s['Mensa']:.2f} · "
             f"Döner {s['Döner']:.2f}")
    return "\n".join(L) + "\n"


# ── 7. price question: does the wording fix it? ──────────────────────────────
PRICE_ONLY = {"Mensa": "Mensa: €3.50 per person.", "Döner": "Döner shop: €7.00 per person."}
# (name, instructions, options, state, expected answer)
PRICE_VARIANTS = [
    ("1 baseline", "Which place is cheaper?", PAIR, STATE, "Mensa"),
    ("2 costs less", "At which place does a meal cost less money?", PAIR, STATE, "Mensa"),
    ("3 lower price in euros", "Which option has the lower price in euros?", PAIR, STATE, "Mensa"),
    ("4 reversed: more expensive", "Which place is more expensive?", PAIR, STATE, "Döner"),
    ("5 price-only options", "Which place is cheaper?", PRICE_ONLY, STATE, "Mensa"),
    ("6 price-only, no story", "Which place is cheaper?", PRICE_ONLY,
     "Two places to eat. Mensa costs €3.50, the Döner shop costs €7.00.", "Mensa"),
    ("7 prices in the question", "The Mensa costs €3.50 and the Döner shop costs €7.00. Which is cheaper?",
     PAIR, STATE, "Mensa"),
    ("8 budget framing", "The group wants to spend as little money as possible. Where should they go?",
     PAIR, STATE, "Mensa"),
]
NOUL_VARIANTS = [
    ("9 yes/no: Mensa cheaper", "The Mensa is cheaper than the Döner shop.", True),
    ("10 yes/no: Döner cheaper", "The Döner shop is cheaper than the Mensa.", False),
]
# Each small question only sees the facts it is about.
FOCUSED = {
    "taste": {"Mensa": "Mensa: mostly vegan dishes.", "Döner": "Döner shop: döner or falafel."},
    "price": PRICE_ONLY,
    "quiet": {"Mensa": "Mensa: crowded and loud at this time.", "Döner": "Döner shop: quieter."},
    "seating": {"Mensa": "Mensa: crowded and loud, hard to sit together.",
                "Döner": "Döner shop: quieter, easy to sit together."},
    "bathroom": {"Mensa": "Mensa: the bathroom is one floor down.",
                 "Döner": "Döner shop: a bathroom right there."},
}


async def exp_price(r: Run) -> dict:
    rows = []
    for name, q, opts, state, want in PRICE_VARIANTS:
        probs, top = await r.choice_probs(opts, state=state, instructions=q)
        rows.append({"variant": name, "question": q, "probs": probs, "top": top, "expected": want,
                     "correct": top == want})
    for name, stmt, truth in NOUL_VARIANTS:
        pv = await r.noul_p(stmt)
        rows.append({"variant": name, "question": stmt, "p_yes": pv, "expected": "yes" if truth else "no",
                     "correct": (pv >= 0.5) == truth})
    focused = []
    for key, q, w in SUBQUESTIONS:
        probs, top = await r.choice_probs(FOCUSED[key], instructions=q)
        focused.append({"key": key, "weight": w, "probs": probs, "top": top})
    total = {k: round(sum(f["weight"] * f["probs"][k] for f in focused) / 100, 4) for k in ("Mensa", "Döner")}
    return {"price_variants": rows, "focused_trick": focused, "focused_total": total}


def price_md(t: dict) -> str:
    L = ["## 7. Price question: wording variants (right answer: Mensa is cheaper)"]
    for row in t["price_variants"]:
        mark = "OK " if row["correct"] else "WRONG"
        if "probs" in row:
            L.append(f"- [{mark}] {row['variant']}: Mensa {row['probs']['Mensa']:.2f} · Döner {row['probs']['Döner']:.2f}"
                     f" (want {row['expected']})")
        else:
            L.append(f"- [{mark}] {row['variant']}: P(yes) {row['p_yes']:.2f} (want {row['expected']})")
    L.append("## Focused trick (each question sees only its own facts)")
    for f in t["focused_trick"]:
        L.append(f"- {f['key']} ({f['weight']}%): Mensa {f['probs']['Mensa']:.2f} · Döner {f['probs']['Döner']:.2f}")
    L.append(f"- weighted total: Mensa {t['focused_total']['Mensa']:.2f} · Döner {t['focused_total']['Döner']:.2f}")
    return "\n".join(L) + "\n"


# ── 8. focused trick with a neutral situation per question ───────────────────
# Run 7 showed the Tuesday story ("three of four want döner") outweighs the question.
# Here each small question gets only its own facts as the situation, nothing about who wants what,
# except the one question that is about exactly that.
NEUTRAL = [  # (key, question, situation, options, weight)
    ("want", "Which place do the friends want to eat at today?",
     "Four friends are choosing where to eat. Three of the four want döner today; one wants the Mensa.",
     {"Mensa": "Mensa.", "Döner": "Döner shop."}, 30),
    ("price", "Which place is cheaper?",
     "Two places to eat. The Mensa costs €3.50 per person, the Döner shop costs €7.00 per person.",
     PRICE_ONLY, 20),
    ("quiet", "Which place is quieter?",
     "Two places to eat. The Mensa is crowded and loud at this time; the Döner shop is quieter.",
     FOCUSED["quiet"], 25),
    ("seating", "Which place has better seating to sit together and talk?",
     "Two places to eat. At the Mensa it is crowded and hard to sit together; at the Döner shop it is easy.",
     FOCUSED["seating"], 15),
    ("bathroom", "At which place is the bathroom closer?",
     "Two places to eat. At the Mensa the bathroom is one floor down; at the Döner shop it is right there.",
     FOCUSED["bathroom"], 10),
]
EXPECTED = {"want": "Döner", "price": "Mensa", "quiet": "Döner", "seating": "Döner", "bathroom": "Döner"}


async def exp_neutral(r: Run) -> dict:
    rows, ms = [], []
    for key, q, state, opts, w in NEUTRAL:
        n0 = len(r.ms)
        probs, top = await r.choice_probs(opts, state=state, instructions=q)
        ms.append(r.ms[n0])
        rows.append({"key": key, "question": q, "weight": w, "probs": probs, "top": top,
                     "expected": EXPECTED[key], "correct": top == EXPECTED[key], "latency_ms": round(r.ms[n0], 1)})
    total = {k: round(sum(x["weight"] * x["probs"][k] for x in rows) / 100, 4) for k in ("Mensa", "Döner")}
    return {"subquestions": rows, "weighted_total": total, "total_latency_ms": round(sum(ms), 1)}


def neutral_md(t: dict) -> str:
    L = ["## 8. Focused trick, neutral situation per question"]
    for x in t["subquestions"]:
        L.append(f"- [{'OK ' if x['correct'] else 'WRONG'}] {x['key']} ({x['weight']}%): Mensa {x['probs']['Mensa']:.2f}"
                 f" · Döner {x['probs']['Döner']:.2f} (want {x['expected']}) · {x['latency_ms']} ms")
    L.append(f"- weighted total: Mensa {t['weighted_total']['Mensa']:.2f} · Döner {t['weighted_total']['Döner']:.2f}"
             f" · 5 calls in {t['total_latency_ms']} ms")
    return "\n".join(L) + "\n"


# ── 9. bathroom question: wording variants ───────────────────────────────────
BATH_SIT = "Two places to eat. At the Mensa the bathroom is one floor down; at the Döner shop it is right there."
BATH_STEPS = {"Mensa": "Mensa: bathroom one floor down, about two minutes away.",
              "Döner": "Döner shop: bathroom next to the tables, a few steps away."}
# (name, question, situation, options, expected)
BATH_VARIANTS = [
    ("1 baseline (run 8)", "At which place is the bathroom closer?", BATH_SIT, FOCUSED["bathroom"], "Döner"),
    ("2 own bathroom", "Which place has its own bathroom right next to the tables?",
     "Two places to eat. At the Mensa the bathroom is one floor down; the Döner shop has its own bathroom "
     "right next to the tables.", {"Mensa": "Mensa.", "Döner": "Döner shop."}, "Döner"),
    ("3 same room", "At which place is the bathroom in the same room as the tables?", BATH_SIT,
     {"Mensa": "Mensa.", "Döner": "Döner shop."}, "Döner"),
    ("4 reversed: walk further", "At which place do you have to walk further to reach the bathroom?", BATH_SIT,
     {"Mensa": "Mensa.", "Döner": "Döner shop."}, "Mensa"),
    ("5 distance in the options", "At which place is the bathroom closer?", "Two places to eat.", BATH_STEPS,
     "Döner"),
    ("6 convenience", "Which place is more convenient if someone needs the bathroom?", BATH_SIT,
     {"Mensa": "Mensa.", "Döner": "Döner shop."}, "Döner"),
    ("7 fewer steps", "Where does it take fewer steps to get to the bathroom?", "Two places to eat.", BATH_STEPS,
     "Döner"),
]
BATH_NOUL = [
    ("8 yes/no: Döner closer", "At the Döner shop the bathroom is closer than at the Mensa.", True),
    ("9 yes/no: Mensa closer", "At the Mensa the bathroom is closer than at the Döner shop.", False),
]


async def exp_bathroom(r: Run) -> dict:
    rows = []
    for name, q, sit, opts, want in BATH_VARIANTS:
        probs, top = await r.choice_probs(opts, state=sit, instructions=q)
        rows.append({"variant": name, "question": q, "probs": probs, "top": top, "expected": want,
                     "correct": top == want})
    for name, stmt, truth in BATH_NOUL:
        pv = await r.noul_p(stmt, state=BATH_SIT)
        rows.append({"variant": name, "question": stmt, "p_yes": pv, "expected": "yes" if truth else "no",
                     "correct": (pv >= 0.5) == truth})
    return {"variants": rows}


def bathroom_md(t: dict) -> str:
    L = ["## 9. Bathroom question: wording variants (right answer: Döner's bathroom is closer)"]
    for row in t["variants"]:
        mark = "OK " if row["correct"] else "WRONG"
        if "probs" in row:
            L.append(f"- [{mark}] {row['variant']}: Mensa {row['probs']['Mensa']:.2f} · Döner {row['probs']['Döner']:.2f}"
                     f" (want {row['expected']})")
        else:
            L.append(f"- [{mark}] {row['variant']}: P(yes) {row['p_yes']:.2f} (want {row['expected']})")
    return "\n".join(L) + "\n"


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
    if "6_system1_trick" in res:
        L += ["", trick_md(res["6_system1_trick"]).rstrip()]
    return "\n".join(L) + "\n"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="clm", choices=["clm", "jev"])
    ap.add_argument("--repeats", type=int, default=10)
    ap.add_argument("--only", choices=["trick", "price", "neutral", "bathroom"], help="run one experiment and save it separately")
    args = ap.parse_args()
    r = Run(args.provider)
    health = await r.client.health()
    print(f"provider {args.provider}: {health.get(args.provider)}")
    if args.only == "bathroom":
        try:
            t = await exp_bathroom(r)
        finally:
            await r.client.aclose()
        t["started"] = time.strftime("%Y-%m-%d %H:%M")
        out_dir = HERE / "results"
        out_dir.mkdir(exist_ok=True)
        (out_dir / f"{args.provider}_bathroom.json").write_text(json.dumps(t, indent=2, ensure_ascii=False),
                                                              encoding="utf-8")
        print("\n" + bathroom_md(t))
        print(f"saved to {out_dir / (args.provider + '_bathroom.json')}")
        return
    if args.only == "neutral":
        try:
            t = await exp_neutral(r)
        finally:
            await r.client.aclose()
        t["started"] = time.strftime("%Y-%m-%d %H:%M")
        out_dir = HERE / "results"
        out_dir.mkdir(exist_ok=True)
        (out_dir / f"{args.provider}_neutral.json").write_text(json.dumps(t, indent=2, ensure_ascii=False),
                                                             encoding="utf-8")
        print("\n" + neutral_md(t))
        print(f"saved to {out_dir / (args.provider + '_neutral.json')}")
        return
    if args.only == "price":
        try:
            t = await exp_price(r)
        finally:
            await r.client.aclose()
        t["started"] = time.strftime("%Y-%m-%d %H:%M")
        out_dir = HERE / "results"
        out_dir.mkdir(exist_ok=True)
        (out_dir / f"{args.provider}_price.json").write_text(json.dumps(t, indent=2, ensure_ascii=False),
                                                           encoding="utf-8")
        print("\n" + price_md(t))
        print(f"saved to {out_dir / (args.provider + '_price.json')}")
        return
    if args.only == "trick":
        try:
            t = await exp_trick(r)
        finally:
            await r.client.aclose()
        t["started"] = time.strftime("%Y-%m-%d %H:%M")
        out_dir = HERE / "results"
        out_dir.mkdir(exist_ok=True)
        (out_dir / f"{args.provider}_trick.json").write_text(json.dumps(t, indent=2, ensure_ascii=False),
                                                           encoding="utf-8")
        print("\n" + trick_md(t))
        print(f"saved to {out_dir / (args.provider + '_trick.json')}")
        return
    started = time.strftime("%Y-%m-%d %H:%M")
    res = {"provider": args.provider, "started": started, "threshold": THRESHOLD}
    try:
        for key, fn in (("1_option_order", exp_order), ("2_extra_option", exp_twin),
                        ("3_repeat_calls", lambda rr: exp_repeat(rr, args.repeats)),
                        ("4_labels_vs_rules", exp_labels), ("5_calibration", exp_calibration),
                        ("6_system1_trick", exp_trick)):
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
