# Phase 3: Case sync and agent workspace

## Run it

```powershell
python -m supportdesk.sim     # simulated Entra ID + Dataverse on http://127.0.0.1:8830
python -m supportdesk.web     # workspace on http://127.0.0.1:8840 (syncs at start, then every 5 min)
```

Sign in with a fictional dev user. To see incremental sync live, change a case in the simulator, then press
**Sync now** as the team lead or admin:

```powershell
curl -X POST "http://127.0.0.1:8830/sim/admin/touch/CAS-0035?text=Any%20news%3F"
```

## Sync (`supportdesk/store.py`)

| Rule | How |
|---|---|
| Incremental | reads `modifiedon ge <watermark>` from the one queue, oldest change first, page by page |
| Nothing missed on the same second | `ge` (not `gt`) on the watermark; the repeats are skipped by the next rule |
| Idempotent | each case's content (fields + messages + status history) is hashed; same hash = no write |
| Fewer calls, less data | the contact (name, email only) is fetched only when the case is new or its customer changed |
| All or nothing | the whole run is one SQLite transaction; any failure = rollback, watermark unchanged, error recorded |
| Visible | every run is logged (`sync_runs`: read / new / updated / unchanged / error / who); "Sync status" page |
| Fresh vs stale | the banner shows **fresh** up to 15 min after the last good sync, then **stale**; a failed run shows the error and the time of the data on screen |
| Source timestamps | each case shows "Changed in Dynamics" (`modifiedon`) and "Synced here" |

Checked live over HTTP: first start read 60 / new 60; restart read 1 / unchanged 1; after a change in the simulator,
"Sync now" read 2 / updated 1 (CAS-0035) / unchanged 1.

## Who can do what (checked on the server, `supportdesk/web.py`)

| | Agent | Team lead | Manager | Admin |
|---|---|---|---|---|
| Case list | own + unassigned new | all in queue | all in queue | **no** (403) |
| Case detail | same rule as the list | yes | yes | **no** |
| Sync now / sync runs | no | yes | no | yes |
| Audit log | no | no | no | yes |

- One `visible()` rule is used for both the list and the detail, so they can never disagree.
- An agent opening someone else's case gets **404, the same as a case that does not exist**, so case ids cannot be probed.
- The admin manages the integration but does not read customer conversations (least privilege).
- Every list, view, sync and every refused request is written to `access_audit`; SQLite triggers refuse UPDATE and DELETE.
- Sessions: signed, HttpOnly, SameSite=Strict cookie, 8 hours; POSTs need the `X-Requested-With` header (CSRF).
- Dev sign-in (fictional users in `config/users.json`) can be switched off (`dev_signin=False`); in production users sign in
  with Microsoft Entra ID and the role comes from the token's app roles.

Checked live in the browser: Lina (agent) sees 23 cases; Lina opening Faiz's CAS-0053 -> 404; Lina sync/audit -> 403;
Hana (lead) sees 60; Sam (admin) case list -> 403, sees only Sync status + Audit log; POST without header -> 403;
all of it, including the refusals, shown in the audit log.

## UI (`supportdesk/static/`)

- Enterprise console style from the guide: dark navy navigation, light workspace, blue/purple accents, status colours.
- Case list: search (case id, title, text, customer), filters (status, priority, category, SLA, owner), open work first
  (breached -> at risk -> on track, then priority, then oldest), finished cases after.
- Case detail: customer and record on the left, conversation and status history in the middle, SLA and the AI assistant
  placeholder (phases 4-6) on the right.
- Security: strict CSP (`script-src 'self'`, no inline script or style), every server value is inserted as text
  (no `innerHTML`), so the prompt-injection text in CAS-0014 / CAS-0043 is shown as plain text.
- Plain HTML/CSS/JS, no build step. (MVP 1 and 2 used Next.js; this can move to React later without API changes.)
- SLA clocks are shown at the demo time of the fictional data (14 Dec 2026 12:00 MYT), because the cases do not move.
