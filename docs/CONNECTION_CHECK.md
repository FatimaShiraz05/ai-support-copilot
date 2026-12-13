# Phase 2 connection check

Run: `python tools/check_dataverse.py` (real HTTP to http://127.0.0.1:8830). Simulated Entra ID + Dataverse, fictional data.

| Check | Result |
|---|---|
| App token (client credentials) + WhoAmI | OK, application user `031a6ad8-ab5d-56f8-8532-8df167a294b1` |
| Incidents read (queue orders-support) | 60 of 60 cases, 3 pages of 25 |
| Field mapping (13 fields per case) | 0 mismatches |
| Incremental read after 2026-12-13T20:03:00Z | 15 records (expected 15) |
| Secured column contact.telephone1 | empty (no privilege) - correct |
| Write attempt (PATCH incident) | refused 403 |
| Audit log lines written | 7 |

**Result: ALL CHECKS PASSED**
