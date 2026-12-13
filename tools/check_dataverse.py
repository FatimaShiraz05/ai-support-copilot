"""Phase 2 connection check: read the case records from Dataverse and verify the field mapping.

    python tools/check_dataverse.py                 # in-process simulator
    python tools/check_dataverse.py --url http://127.0.0.1:8830   # a running simulator over real HTTP

Writes docs/CONNECTION_CHECK.md. Needs DATAVERSE_* variables (see .env.example); for the in-process run the
simulator's development values are used when they are not set.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from supportdesk.dataverse import AuditLog, DataverseClient, DataverseError, Settings  # noqa: E402
from supportdesk.mapping import from_dataverse, mapping  # noqa: E402
from supportdesk.rules import priority_for  # noqa: E402
from supportdesk.sim import ORG_URL, READER_APP_ID, TENANT, create_app  # noqa: E402

DEV_DEFAULTS = {"DATAVERSE_TENANT": TENANT, "DATAVERSE_CLIENT_ID": READER_APP_ID,
                "DATAVERSE_CLIENT_SECRET": "sim-dev-secret-not-real", "DATAVERSE_URL": ORG_URL}


def expected(case: dict) -> dict:
    utc = lambda iso: datetime.fromisoformat(iso).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return {"status": case["status_history"][-1]["status"], "priority": priority_for(case["labels"]["urgency"]),
            "urgency": case["labels"]["urgency"], "category": case["labels"]["category"], "channel": case["channel"],
            "queue": case["queue"], "owner": case["owner"], "created_on": utc(case["created_on"]),
            "modified_on": utc(case["status_history"][-1]["at"]), "title": case["title"],
            "description": case["messages"][0]["text"], "order_id": case["order"]["order_id"],
            "order_value_myr": case["order"]["value_myr"]}


def run(client: DataverseClient, cases: list[dict]) -> dict:
    cols = mapping()["read_columns"]
    who = client.whoami()
    records = list(client.iter_incidents(cols, page_size=25))
    pages = sum(1 for e in client.audit.entries if e.get("path", "").endswith("/incidents") and e["status"] == 200)
    by_id = {c["case_id"]: c for c in cases}
    mismatches, mapped = [], []
    for rec in records:
        got = from_dataverse(rec)
        mapped.append(got)
        want = expected(by_id[got["case_id"]])
        for k, v in want.items():
            if got[k] != v:
                mismatches.append(f"{got['case_id']} {k}: got {got[k]!r}, expected {v!r}")
    # incremental read: only records changed after a watermark
    mark = sorted(m["modified_on"] for m in mapped)[44]
    newer = list(client.iter_incidents(["ticketnumber", "modifiedon"], modified_after=mark, page_size=25))
    # least privilege: secured phone column comes back empty; writes are refused
    contact = client.get_contact(mapped[0]["customer_ref"], ["fullname", "emailaddress1", "telephone1"])
    try:
        client.http.patch(f"{client.base}/incidents({mapped[0]['dataverse_id']})", json={"title": "x"},
                          headers={"Authorization": f"Bearer {client._get_token()}"}).raise_for_status()
        write = "ALLOWED (wrong)"
    except httpx.HTTPStatusError as e:
        write = f"refused {e.response.status_code}"
    return {
        "who": who, "records": len(records), "cases": len(cases), "pages": pages, "mismatches": mismatches,
        "fields_checked": len(expected(cases[0])),
        "incremental": {"after": mark, "count": len(newer), "expected": sum(m["modified_on"] > mark for m in mapped)},
        "contact_phone": contact.get("telephone1"), "contact_has_name": bool(contact.get("fullname")), "write": write,
        "audit_lines": len(client.audit.entries),
    }


def to_markdown(r: dict, mode: str) -> str:
    ok = not r["mismatches"] and r["records"] == r["cases"] and r["incremental"]["count"] == r["incremental"]["expected"]
    lines = [
        "# Phase 2 connection check",
        "",
        f"Run: `python tools/check_dataverse.py` ({mode}). Simulated Entra ID + Dataverse, fictional data.",
        "",
        "| Check | Result |",
        "|---|---|",
        f"| App token (client credentials) + WhoAmI | OK, application user `{r['who']['UserId']}` |",
        f"| Incidents read (queue orders-support) | {r['records']} of {r['cases']} cases, {r['pages']} pages of 25 |",
        f"| Field mapping ({r['fields_checked']} fields per case) | {len(r['mismatches'])} mismatches |",
        f"| Incremental read after {r['incremental']['after']} | {r['incremental']['count']} records "
        f"(expected {r['incremental']['expected']}) |",
        f"| Secured column contact.telephone1 | {'empty (no privilege) - correct' if r['contact_phone'] is None else 'RETURNED - wrong'} |",
        f"| Write attempt (PATCH incident) | {r['write']} |",
        f"| Audit log lines written | {r['audit_lines']} |",
        "",
        f"**Result: {'ALL CHECKS PASSED' if ok and r['contact_phone'] is None and r['write'].startswith('refused 403') else 'FAILED'}**",
    ]
    if r["mismatches"]:
        lines += ["", "Mismatches:", ""] + [f"- {m}" for m in r["mismatches"]]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="base URL of a running simulator (real HTTP)")
    args = ap.parse_args()
    for k, v in DEV_DEFAULTS.items():
        os.environ.setdefault(k, v)
    settings = Settings.from_env()
    cases = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))["cases"]
    audit = AuditLog(ROOT / "data" / "audit" / "dataverse.jsonl")
    if args.url:
        if "ENTRA_AUTHORITY" not in os.environ:  # simulator: token endpoint lives on the same server
            settings.authority = args.url
        http, base, mode = httpx.Client(timeout=30), args.url, f"real HTTP to {args.url}"
    else:
        from fastapi.testclient import TestClient

        http, base, mode = TestClient(create_app(cases)), "http://testserver", "in-process"
        settings.authority = "http://testserver"
    client = DataverseClient(settings, http, base_url=base, audit=audit)
    try:
        result = run(client, cases)
    except DataverseError as e:
        print(f"FAILED: {e}")
        return 1
    text = to_markdown(result, mode)
    (ROOT / "docs" / "CONNECTION_CHECK.md").write_text(text, encoding="utf-8")
    print(text)
    return 0 if "ALL CHECKS PASSED" in text else 1


if __name__ == "__main__":
    sys.exit(main())
