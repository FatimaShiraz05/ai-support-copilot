"""Workspace case <-> Dataverse incident record. Plain code, both ways, tested on all 60 cases."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from functools import lru_cache

from .rules import CONFIG, priority_for

FORMATTED = "@OData.Community.Display.V1.FormattedValue"
_NS = uuid.UUID("6f1c6a52-0c7e-4f1e-9a39-6b8f2f4e0001")  # fixed namespace -> stable fake GUIDs


class MappingError(ValueError):
    pass


@lru_cache
def mapping() -> dict:
    return json.loads((CONFIG / "dataverse_mapping.json").read_text(encoding="utf-8"))


def guid(kind: str, key: str) -> str:
    """Stable fake Dataverse GUID for a record (same input -> same GUID)."""
    return str(uuid.uuid5(_NS, f"{kind}:{key}"))


def _utc(iso: str) -> str:
    """Dataverse returns UTC timestamps like 2026-12-14T04:00:00Z."""
    return datetime.fromisoformat(iso).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reverse(table: dict) -> dict:
    return {v: k for k, v in table.items()}


def to_dataverse(case: dict) -> dict:
    """The incident record Dataverse would hold for this case (used to seed the simulator)."""
    m = mapping()
    status = case["status_history"][-1]["status"]
    st = m["status"][status]
    owner = case.get("owner")
    return {
        "incidentid": guid("incident", case["case_id"]),
        "ticketnumber": case["case_id"],
        "title": case["title"],
        "description": case["messages"][0]["text"],
        "createdon": _utc(case["created_on"]),
        "modifiedon": _utc(case["status_history"][-1]["at"]),
        "statecode": st["statecode"],
        "statuscode": st["statuscode"],
        "prioritycode": m["prioritycode"][priority_for(case["labels"]["urgency"])],
        "ksa_urgency": m["ksa_urgency"][case["labels"]["urgency"]],
        "ksa_category": m["ksa_category"][case["labels"]["category"]],
        "caseorigincode": m["caseorigincode"][case["channel"]],
        "ksa_queue": case["queue"],
        "_ownerid_value": guid("systemuser", owner) if owner else None,
        f"_ownerid_value{FORMATTED}": owner,
        "_customerid_value": guid("contact", case["customer"]["customer_id"]),
        "ksa_orderid": case["order"]["order_id"],
        "ksa_ordervalue": case["order"]["value_myr"],
    }


def from_dataverse(rec: dict) -> dict:
    """Workspace fields from one incident record. Unknown option values are refused, never guessed."""
    m = mapping()
    pair = (rec.get("statecode"), rec.get("statuscode"))
    statuses = {(v["statecode"], v["statuscode"]): k for k, v in m["status"].items()}
    if pair not in statuses:
        raise MappingError(f"{rec.get('ticketnumber')}: unknown statecode/statuscode {pair}")

    def pick(table: str, value):
        found = _reverse(m[table]).get(value)
        if found is None:
            raise MappingError(f"{rec.get('ticketnumber')}: unknown {table} value {value!r}")
        return found

    urgency = pick("ksa_urgency", rec.get("ksa_urgency"))
    if m["prioritycode"][priority_for(urgency)] != rec.get("prioritycode"):
        raise MappingError(f"{rec.get('ticketnumber')}: prioritycode {rec.get('prioritycode')} does not match urgency {urgency}")
    for col in ("ticketnumber", "title", "createdon", "modifiedon"):
        if not rec.get(col):
            raise MappingError(f"{rec.get('ticketnumber')}: {col} is empty")
    return {
        "case_id": rec["ticketnumber"],
        "dataverse_id": rec.get("incidentid"),
        "title": rec["title"],
        "description": rec.get("description") or "",
        "created_on": rec["createdon"],
        "modified_on": rec["modifiedon"],
        "status": statuses[pair],
        "priority": priority_for(urgency),
        "urgency": urgency,
        "category": pick("ksa_category", rec.get("ksa_category")),
        "channel": pick("caseorigincode", rec.get("caseorigincode")),
        "queue": rec.get("ksa_queue"),
        "owner": rec.get(f"_ownerid_value{FORMATTED}"),
        "customer_ref": rec.get("_customerid_value"),
        "order_id": rec.get("ksa_orderid"),
        "order_value_myr": rec.get("ksa_ordervalue"),
    }
