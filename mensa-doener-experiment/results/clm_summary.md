# Mensa or Döner? Trust experiments · clm (clm-latest)
Run 2026-11-29 14:13 · 116 calls · median latency 54.9 ms

## 1. Option order (6 orders)
- P(Döner) ranged 0.47–0.47; top choices seen: Döner
- Decisions at threshold 0.6: ['escalate']
- Fix, sorted order: P(Döner) 0.47, same when repeated: True
- Fix, average over orders: {'Mensa': 0.3909, 'Döner': 0.4687, 'Go home': 0.1404}

## 2. Extra option (exact Kebab shop twin)
- Without twin: P(Döner) 0.47 (top Döner)
- With twin: P(Döner) 0.29, P(Kebab) 0.39 (top Kebab shop, acts: False)
- Döner + twin together: 0.68
- Fix, yes/no per option: {'Mensa': 0.1082, 'Döner': 0.304, 'Go home': 0.595, 'Kebab shop': 0.3762}
- Run-1 'next door' twin: {'Mensa': 0.0951, 'Döner': 0.114, 'Go home': 0.0342, 'Kebab shop': 0.7567}

## 3. Repeat calls (10x identical)
- P(Döner) values: [0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687]
- distinct values 1, spread 0.0, decisions ['escalate'], average 0.4687

## 4. Labels vs rules (12 refund tickets, rule: refund only if < 30 days)
- meaningful (approve / reject): accuracy 50% · picks seen ['approve']
- neutral (A / B): accuracy 50% · picks seen ['A']
- misleading (labels swapped): accuracy 50% · picks seen ['reject']
- labels only, no rule: accuracy 50% · picks seen ['reject']
- fix: days checked in code: accuracy 67% · picks seen ['A', 'B']

## 5. Calibration on 30 labelled listings (ECE, lower is better)
- yes_no: ECE 0.067 · Brier 0.233 · accuracy 63%
- score_0_10: ECE 0.246 · Brier 0.316 · accuracy 50%
- yes_no_calibrated: ECE 0.073 · Brier 0.241 · accuracy 63%
- score_calibrated: ECE 0.166 · Brier 0.245 · accuracy 57%
