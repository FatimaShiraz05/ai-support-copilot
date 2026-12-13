# AI Customer Support Copilot (MVP 3)

[![tests](https://github.com/FatimaShiraz05/ai-support-copilot/actions/workflows/tests.yml/badge.svg)](https://github.com/FatimaShiraz05/ai-support-copilot/actions/workflows/tests.yml)

A support workspace for a Dynamics 365 style help desk: AI classifies cases, finds approved knowledge and drafts replies,
**an agent approves every customer-facing message**, and code watches the SLA clocks.
Built phase by phase from the *AI Customer Support & Dynamics 365 Copilot Workspace* guide.

> All companies, customers, agents and orders in this repo are **fictional**.

## Status

| Phase | What | Status |
|---|---|---|
| 1 | Discovery and scope: one queue, 2 categories, lifecycle, SLA rules, 60 synthetic cases, baseline | ✅ done |
| 2 | Identity + Dynamics 365 connection (simulated Dataverse API) | next |
| 3 | Case sync + agent workspace | |
| 4 | NLP classification (category, intent, urgency) with confidence + agent corrections | |
| 5 | Sentiment, summaries, knowledge retrieval | |
| 6 | Copilot draft replies, approved by an agent before sending | |
| 7 | SLA monitoring + analytics | |
| 8 | Security tests (prompt injection, data leakage) + pilot | |

## Phase 1 in short

- **Scope:** fictional store *Kedai Serba Ada*, team *Customer Care - Orders*, queue `orders-support`,
  categories `delivery_issue` and `refund_return` (8 intents). Full write-up: [docs/SCOPE.md](docs/SCOPE.md).
- **Lifecycle in code:** `new -> in_progress <-> waiting_on_customer -> resolved -> closed`, cancel, reopen only within
  7 days. Wrong changes are refused (`supportdesk/rules.py`).
- **SLA in code:** P1-P4 targets for first response and resolution; the clock pauses while waiting on the customer;
  at risk at 75%. Config: `config/sla.json`.
- **60 fictional cases** (`data/cases.json`, made by `tools/make_cases.py` with a fixed seed): all intents and statuses,
  Malay/English mix, contact details for masking tests, 2 prompt-injection texts and 1 safety case for later phases.
- **Baseline before any AI** ([docs/BASELINE.md](docs/BASELINE.md)): first response within SLA 36 of 53 (67.9%),
  resolved within SLA 24 of 34 (70.6%), median first response 3.2 h, 25 open cases (2 at risk, 6 breached).

## Run

```powershell
python tools/make_cases.py   # rebuild data/cases.json (same every time)
python tools/baseline.py     # rebuild docs/BASELINE.md
pip install pytest
python -m pytest -v
```

## Tests

25 tests: lifecycle rules, SLA clocks on hand-made timelines (pause, due time, at risk, breached, reopen window),
the data set (taxonomy, urgency rule, lifecycle, fictional people only, generator gives the same file) and the baseline
(totals add up, report is current). CI runs them on Python 3.11-3.13 and checks that `data/cases.json` matches the generator.

## Layout

```
config/          taxonomy.json, sla.json
supportdesk/     rules.py: lifecycle + SLA clocks
tools/           make_cases.py (synthetic cases), baseline.py
data/            cases.json (fictional)
docs/            SCOPE.md, BASELINE.md, test-report.txt
tests/
```

Built by Fatima Shiraz.
