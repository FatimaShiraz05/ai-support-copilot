"""Baseline numbers from the fictional cases (docs/BASELINE.md).

The guide says: measure the baseline first, set numeric targets only after that.
Every number is computed here by code from case timestamps.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from supportdesk.rules import sla_state  # noqa: E402

PRIORITIES = ("P1", "P2", "P3", "P4")


def pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def baseline(data: dict) -> dict:
    now = datetime.fromisoformat(data["generated_for_now"])
    cases = data["cases"]
    states = {c["case_id"]: sla_state(c, now) for c in cases}
    last = {c["case_id"]: c["status_history"][-1]["status"] for c in cases}

    answered = [s for s in states.values() if s.first_response_at is not None]
    fr_hours = [
        (s.first_response_at - datetime.fromisoformat(c["created_on"])).total_seconds() / 3600
        for c in cases if (s := states[c["case_id"]]).first_response_at is not None
    ]
    finished = [s for cid, s in states.items() if last[cid] in ("resolved", "closed")]
    open_ids = [cid for cid, st in last.items() if st not in ("resolved", "closed", "cancelled")]
    resolve_hours = [s.resolution_hours for s in finished]

    return {
        "now": now.isoformat(),
        "cases": len(cases),
        "by_status": dict(Counter(last.values())),
        "first_response": {
            "answered": len(answered),
            "met": sum(s.first_response == "met" for s in answered),
            "compliance_pct": pct(sum(s.first_response == "met" for s in answered), len(answered)),
            "median_hours": round(statistics.median(fr_hours), 2) if fr_hours else None,
            "waiting_for_first_reply": len(cases) - len(answered),
        },
        "resolution": {
            "finished": len(finished),
            "met": sum(s.resolution == "met" for s in finished),
            "compliance_pct": pct(sum(s.resolution == "met" for s in finished), len(finished)),
            "median_clock_hours": round(statistics.median(resolve_hours), 2) if resolve_hours else None,
        },
        "open": {
            "count": len(open_ids),
            "by_priority": {p: sum(states[c].priority == p for c in open_ids) for p in PRIORITIES},
            "at_risk": sum(states[c].resolution == "at_risk" for c in open_ids),
            "breached": sum(states[c].resolution == "breached" for c in open_ids),
            "paused": sum(states[c].resolution == "paused" for c in open_ids),
        },
        "reopened": sum(
            1 for c in cases
            if any(a["status"] == "resolved" and b["status"] == "in_progress"
                   for a, b in zip(c["status_history"], c["status_history"][1:], strict=False))
        ),
    }


def to_markdown(b: dict) -> str:
    fr, res, op = b["first_response"], b["resolution"], b["open"]
    lines = [
        "# Baseline (fictional cases)",
        "",
        f"Measured at {b['now']} over {b['cases']} fictional cases of the `orders-support` queue.",
        "Made by `python tools/baseline.py`. These are the **before** numbers; targets are set after this (guide, section 12).",
        "",
        "| Measure | Value |",
        "|---|---:|",
        f"| First response within SLA | {fr['met']} of {fr['answered']} answered ({fr['compliance_pct']}%) |",
        f"| Median time to first response | {fr['median_hours']} h |",
        f"| Cases still waiting for a first reply | {fr['waiting_for_first_reply']} |",
        f"| Resolved within SLA | {res['met']} of {res['finished']} finished ({res['compliance_pct']}%) |",
        f"| Median resolution time (SLA clock hours) | {res['median_clock_hours']} h |",
        f"| Open cases | {op['count']} |",
        f"| Open: SLA at risk / breached / paused | {op['at_risk']} / {op['breached']} / {op['paused']} |",
        f"| Reopened cases | {b['reopened']} |",
        "",
        "Open cases by priority: " + ", ".join(f"{p} {n}" for p, n in op["by_priority"].items()),
        "",
        "Cases by status: " + ", ".join(f"{k} {v}" for k, v in sorted(b["by_status"].items())),
        "",
        "Not measurable yet (need the workspace from phase 3+): time to triage, average handling time,",
        "agent override rate, suggestion usefulness, agent adoption.",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    data = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))
    b = baseline(data)
    (ROOT / "docs" / "BASELINE.md").write_text(to_markdown(b), encoding="utf-8")
    print(json.dumps(b, indent=2))


if __name__ == "__main__":
    main()
