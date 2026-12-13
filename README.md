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
| 2 | Identity + Dynamics 365 connection (simulated Entra ID + Dataverse Web API) | ✅ done |
| 3 | Case sync + agent workspace (roles checked on the server, audit log) | ✅ done |
| 4 | NLP classification (category, intent, urgency) with confidence + agent corrections | next |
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

## Phase 2 in short

Dynamics 365 is **simulated** (a real trial needs a card). Details: [docs/INTEGRATION.md](docs/INTEGRATION.md).

- `supportdesk/sim.py`: simulated Entra ID token endpoint (client credentials, signed tokens with expiry and audience)
  and Dataverse Web API (`incidents`, `contacts`, `WhoAmI`, `$select`, `$filter`, paging with `@odata.nextLink`,
  a secured column, Dataverse-style 400/401/403/404 errors, 429 service protection, injectable 503s).
- `supportdesk/dataverse.py`: read-only client: token cache and refresh, paging, incremental reads by `modifiedon`,
  retries with `Retry-After` / backoff, append-only audit log without customer data, secret only from the environment.
- `supportdesk/mapping.py`: case <-> `incident` field mapping; unknown values are refused, not guessed.
- Real run over HTTP ([docs/CONNECTION_CHECK.md](docs/CONNECTION_CHECK.md)): 60/60 records, 0 mapping mismatches,
  incremental read correct, phone column hidden, write refused 403. **ALL CHECKS PASSED.**

## Phase 3 in short

Details: [docs/WORKSPACE.md](docs/WORKSPACE.md).

- **Incremental, idempotent sync** from Dataverse into a small local store: watermark on `modifiedon` (`ge`),
  content hash so repeats change nothing, one transaction per run (a failure changes nothing and keeps the watermark),
  every run logged, fresh / stale banner, "Changed in Dynamics" and "Synced here" on every case.
- **Agent workspace** (`python -m supportdesk.web`): case list with search and filters, open work sorted by SLA risk,
  case detail (customer, conversation, status history, SLA), sync status page, audit log page.
- **Roles on the server:** agent = own + unassigned new cases; team lead and manager = whole queue; admin = sync and
  audit but **no case content**. Someone else's case returns 404 (same as "does not exist"). Every view and every
  refusal goes to an append-only audit table.
- **Web security:** strict CSP, no inline script, all text inserted as text (customer text is untrusted),
  HttpOnly + SameSite=Strict session cookie, CSRF header on POST.

## Run

```powershell
python tools/make_cases.py   # rebuild data/cases.json (same every time)
python tools/baseline.py     # rebuild docs/BASELINE.md
pip install -r requirements.txt pytest
python -m supportdesk.sim                                   # simulator on http://127.0.0.1:8830
python tools/check_dataverse.py --url http://127.0.0.1:8830 # phase 2 connection check
python -m supportdesk.web                                   # workspace on http://127.0.0.1:8840
python -m pytest -v
```

## Tests

69 tests. Phase 1: lifecycle rules, SLA clocks on hand-made timelines (pause, due time, at risk, breached, reopen window),
the data set (taxonomy, urgency rule, lifecycle, fictional people only, generator gives the same file) and the baseline
(totals add up, report is current). Phase 2: token errors, forged/expired tokens, token reuse and refresh, paging,
incremental reads, least privilege (403, secured column), retries and service protection, secrets never logged,
audit without customer data, mapping on all 60 cases. Phase 3: first / repeat / incremental sync, rollback on a
failure part-way through, freshness, every role rule, 404 for other agents' cases, CSRF header, session expiry,
append-only audit, security headers, no `innerHTML` in the UI. CI runs them on Python 3.11-3.13 and checks that `data/cases.json` matches the generator.

## Layout

```
config/          taxonomy.json, sla.json, dataverse_mapping.json, users.json (fictional workspace users)
supportdesk/     rules.py (lifecycle + SLA), mapping.py, dataverse.py (client), sim.py (simulated Entra + Dataverse),
                 store.py (local store + sync), web.py (API + roles), static/ (workspace UI)
tools/           make_cases.py (synthetic cases), baseline.py, check_dataverse.py
data/            cases.json (fictional)
docs/            SCOPE.md, BASELINE.md, INTEGRATION.md, CONNECTION_CHECK.md, WORKSPACE.md, test-report.txt
tests/
```

Built by Fatima Shiraz.
