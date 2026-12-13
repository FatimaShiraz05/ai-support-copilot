# Baseline (fictional cases)

Measured at 2026-12-14T12:00:00+08:00 over 60 fictional cases of the `orders-support` queue.
Made by `python tools/baseline.py`. These are the **before** numbers; targets are set after this (guide, section 12).

| Measure | Value |
|---|---:|
| First response within SLA | 36 of 53 answered (67.9%) |
| Median time to first response | 3.2 h |
| Cases still waiting for a first reply | 7 |
| Resolved within SLA | 24 of 34 finished (70.6%) |
| Median resolution time (SLA clock hours) | 24.96 h |
| Open cases | 25 |
| Open: SLA at risk / breached / paused | 2 / 6 / 1 |
| Reopened cases | 1 |

Open cases by priority: P1 4, P2 13, P3 6, P4 2

Cases by status: cancelled 1, closed 25, in_progress 17, new 7, resolved 9, waiting_on_customer 1

Not measurable yet (need the workspace from phase 3+): time to triage, average handling time,
agent override rate, suggestion usefulness, agent adoption.
