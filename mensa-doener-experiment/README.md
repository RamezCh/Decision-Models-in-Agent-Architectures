# Mensa or Döner? Trust experiments

Tests the trust issues from the presentation (option order, extra options, repeat calls,
labels vs rules, calibration) on **our own model**, and checks whether each fix works.

## Run

```bash
# 1. make CLM reachable (see k8s/README.md)
kubectl -n vpdx3758 port-forward pod/clm 8700:8700

# 2. from the repo root, in the project's virtualenv
python mensa-doener-experiment/run_experiment.py          # CLM, ~100 calls, under a minute
python mensa-doener-experiment/run_experiment.py --provider jev   # optional, needs TYPESAFE_API_KEY
```

Results land in `mensa-doener-experiment/results/`:
`clm_results.json` (every number) and `clm_summary.md` (readable).

## What each experiment does

| # | Problem tested | How | Fix tested |
|---|---|---|---|
| 1 | Option order | Mensa / Döner / Go home in all 6 orders | one fixed (sorted) order; average over orders |
| 2 | Extra option | add "Kebab shop", a near-twin of Döner | remove the twin; one yes/no question per option |
| 3 | Repeat calls | identical request 10 times | average the repeats |
| 4 | Labels vs rules | 12 refund tickets, rule "refund only if < 30 days" written in the definitions; labels meaningful, neutral (A/B), swapped, or rule removed | neutral labels |
| 5 | Calibration | 30 labelled flat listings from the scam demo: yes/no vs 0–10 score | yes/no + leave-one-out Platt calibration |

Nothing is simulated: a failed call stops the run. The scenario and tickets are small
classroom examples, so read the results as an illustration, not a benchmark.
