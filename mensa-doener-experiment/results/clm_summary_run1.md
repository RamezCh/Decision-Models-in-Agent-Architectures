# Mensa or Döner? Trust experiments · clm (clm-latest)
Run 2026-11-29 14:10 · 103 calls · median latency 67.7 ms

## 1. Option order (6 orders)
- P(Döner) ranged 0.47–0.47; top choices seen: Döner
- Decisions at threshold 0.6: ['escalate']
- Fix, sorted order: P(Döner) 0.47, same when repeated: True
- Fix, average over orders: {'Mensa': 0.3909, 'Döner': 0.4687, 'Go home': 0.1404}

## 2. Extra option (Kebab shop twin)
- Without twin: P(Döner) 0.47 (top Döner)
- With twin: P(Döner) 0.11, P(Kebab) 0.76 (top Kebab shop, acts: True)
- Fix, yes/no per option: {'Mensa': 0.1082, 'Döner': 0.304, 'Go home': 0.595, 'Kebab shop': 0.349}

## 3. Repeat calls (10x identical)
- P(Döner) values: [0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687, 0.4687]
- distinct values 1, spread 0.0, decisions ['escalate'], average 0.4687

## 4. Labels vs rules (12 refund tickets, rule: refund only if < 30 days)
- meaningful (approve / reject): accuracy 50%
- neutral (A / B): accuracy 50%
- misleading (labels swapped): accuracy 50%
- labels only, no rule: accuracy 50%

## 5. Calibration on 30 labelled listings (ECE, lower is better)
- yes_no: ECE 0.067 · Brier 0.233 · accuracy 63%
- score_0_10: ECE 0.246 · Brier 0.316 · accuracy 50%
- yes_no_calibrated: ECE 0.073 · Brier 0.241 · accuracy 63%
- score_calibrated: ECE 0.166 · Brier 0.245 · accuracy 57%
