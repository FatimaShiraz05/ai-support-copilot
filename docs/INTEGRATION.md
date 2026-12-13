# Phase 2: Identity and Dynamics 365 connection

**Decision (Fatima, 14 Dec 2026): Dynamics 365 is simulated.** A real trial needs a payment card and renews itself.
The simulator (`supportdesk/sim.py`) copies the parts of Entra ID and the Dataverse Web API that the integration depends on,
so the client code (`supportdesk/dataverse.py`) is the same code that would talk to a real development environment.

## 1. App registration (Entra ID)

| Setting | Value (fictional) |
|---|---|
| App registration | `ksa-support-workspace-reader` |
| Client ID | `11111111-2222-4333-8444-555555555555` |
| Flow | OAuth 2.0 client credentials (app-only, no user password) |
| Scope | `https://ksa-dev.crm5.dynamics.com/.default` |
| Token lifetime | 60 min; the client refreshes 5 min early, and once more if Dataverse answers 401 |
| Dataverse application user | security role **KSA Workspace Reader** |

Agent sign-in (users with roles: agent, team lead, manager, admin) comes in phase 3, with server-side checks.

## 2. Least privilege

| Privilege (simulated as app role) | Reader app | Why |
|---|---|---|
| `incident.read` | yes | list and open cases |
| `contact.read` | yes | customer name and email for the case view |
| `contact.read_secured` (column security on `telephone1`) | **no** | the workspace does not need phone numbers; the column comes back empty |
| `incident.write` | **no** | phase 2 is read-only; any POST/PATCH/DELETE gets 403 |

Tested: `tests/test_dataverse.py` (missing role -> 403, secured column empty, write -> 403).

## 3. Field mapping (`config/dataverse_mapping.json`, `supportdesk/mapping.py`)

| Workspace | Dataverse `incident` |
|---|---|
| case_id | `ticketnumber` |
| title, description | `title`, `description` |
| created_on, modified_on | `createdon`, `modifiedon` (UTC) |
| status | `statecode` + `statuscode` (New and Closed are custom status reasons 778210000 / 778210001) |
| priority | `prioritycode` (P1/P2 -> 1 High, P3 -> 2 Normal, P4 -> 3 Low) |
| urgency, category | custom choices `ksa_urgency`, `ksa_category` |
| channel | `caseorigincode` (email 2, web 3, chat 778210002 custom) |
| queue | `ksa_queue` |
| owner | `_ownerid_value` + formatted name annotation |
| customer | `_customerid_value` (contact) |
| order | `ksa_orderid`, `ksa_ordervalue` |

Unknown option values, an empty title, or a `prioritycode` that does not match the urgency are **refused, never guessed**.
Checked on all 60 cases, 13 fields each: 0 mismatches ([CONNECTION_CHECK.md](CONNECTION_CHECK.md)).

## 4. Reading

- `$select` only the 16 columns the workspace needs (not `*`).
- `$filter=ksa_queue eq 'orders-support'` (one queue) and, for incremental reads, `modifiedon gt <watermark>`.
- `$orderby=modifiedon asc`, page size via `Prefer: odata.maxpagesize`, follow `@odata.nextLink` until it is missing.
- Phase 3 stores the last `modifiedon` seen as the watermark and makes processing idempotent (same record twice = no change).

## 5. Rate limits and failure behaviour

| Situation | What the client does |
|---|---|
| 429 (service protection) | waits the `Retry-After` seconds, then retries |
| 502 / 503 / 504 | backs off 1, 2, 4, 8 s (or `Retry-After` if sent) |
| still failing after 4 retries | raises `DataverseError(status, code, message)`; nothing half-written |
| 401 | gets a new token once and retries; a second 401 is an error |
| 403 / 400 / 404 | no retry (it would fail the same way); error with Dataverse's code and message |

Real Dataverse limits are per user per 5 minutes (number of requests, execution time, concurrent requests).
The simulator applies a request limit per app (default 600 per 5 min; tests use 3 per minute).
Phase 3 will show sync status and a "stale data" banner when the last good sync is too old.

## 6. Secrets

- The client secret is read only from the environment (`DATAVERSE_CLIENT_SECRET`); `.env` is in `.gitignore`;
  `.env.example` holds the simulator's fake values only.
- For a real environment: AWS Secrets Manager (same as MVP 1 / MVP 2), or a certificate instead of a secret.
- `Settings.__repr__` hides the secret; the audit log and error messages never contain it (tested).

## 7. Audit log

Every token request and API call appends one JSON line to `data/audit/dataverse.jsonl` (not committed):

```json
{"at": "2026-12-13T22:45:35.212169Z", "actor": "1111...5555", "action": "GET",
 "path": "/api/data/v9.2/incidents", "status": 200, "attempt": 1, "ms": 5.9, "records": 15}
```

It records who, what, result, retries, duration and record count, and **no case text, names, emails or order numbers** (tested).

## 8. How it was checked

`python tools/check_dataverse.py --url http://127.0.0.1:8830` against the simulator running as a real HTTP server
(`python -m supportdesk.sim`): ALL CHECKS PASSED (token + WhoAmI, 60/60 records in 3 pages, 0 mapping mismatches,
incremental read 15/15, secured column empty, write refused 403). The same check runs in CI in-process.

## 9. Moving to a real Dynamics 365 dev environment later

1. Fatima creates the environment and app registration (her accounts, her decision on cost).
2. Create the custom columns/choices from section 3 (or change the mapping file to the client's real columns).
3. Set the five `DATAVERSE_*` / `ENTRA_AUTHORITY` variables (authority = `https://login.microsoftonline.com`).
4. Run `python tools/check_dataverse.py --url https://<org>.crm5.dynamics.com`.
