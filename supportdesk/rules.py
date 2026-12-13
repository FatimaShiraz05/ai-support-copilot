"""Phase 1 business rules in code: taxonomy, case lifecycle and SLA clocks.

AI (later phases) may suggest labels; every rule here is plain, tested code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config"

STATUSES = ("new", "in_progress", "waiting_on_customer", "resolved", "closed", "cancelled")
# Lifecycle map. "resolved -> in_progress" is a reopen and is only allowed inside the reopen window.
TRANSITIONS = {
    "new": {"in_progress", "cancelled"},
    "in_progress": {"waiting_on_customer", "resolved", "cancelled"},
    "waiting_on_customer": {"in_progress", "resolved", "cancelled"},
    "resolved": {"closed", "in_progress"},
    "closed": set(),
    "cancelled": set(),
}
# The SLA clock runs only in these statuses (paused while waiting on the customer or after resolving).
CLOCK_RUNS = {"new", "in_progress"}


@lru_cache
def taxonomy() -> dict:
    return json.loads((CONFIG / "taxonomy.json").read_text(encoding="utf-8"))


@lru_cache
def sla_config() -> dict:
    return json.loads((CONFIG / "sla.json").read_text(encoding="utf-8"))


def intents_for(category: str) -> set[str]:
    return set(taxonomy()["categories"][category]["intents"])


def priority_for(urgency: str) -> str:
    return sla_config()["priority_from_urgency"][urgency]


class LifecycleError(ValueError):
    pass


def check_history(history: list[tuple[datetime, str]]) -> None:
    """Raise LifecycleError if the status history breaks the lifecycle map."""
    if not history:
        raise LifecycleError("empty status history")
    if history[0][1] != "new":
        raise LifecycleError(f"a case must start as 'new', not '{history[0][1]}'")
    window = timedelta(days=sla_config()["reopen_window_days"])
    resolved_at = None
    for (t0, s0), (t1, s1) in zip(history, history[1:], strict=False):
        if s1 not in STATUSES:
            raise LifecycleError(f"unknown status '{s1}'")
        if t1 < t0:
            raise LifecycleError(f"status '{s1}' at {t1.isoformat()} is earlier than the step before")
        if s1 not in TRANSITIONS[s0]:
            raise LifecycleError(f"'{s0}' cannot change to '{s1}'")
        if s0 == "resolved" and s1 == "in_progress" and resolved_at and t1 - resolved_at > window:
            raise LifecycleError(f"reopen after {window.days} days is not allowed; open a new case")
        resolved_at = t1 if s1 == "resolved" else resolved_at


def running_hours(history: list[tuple[datetime, str]], until: datetime) -> float:
    """Hours the SLA clock has run from the first status until `until`."""
    total = timedelta()
    for i, (start, status) in enumerate(history):
        if start >= until:
            break
        end = history[i + 1][0] if i + 1 < len(history) else until
        if status in CLOCK_RUNS:
            total += min(end, until) - start
    return total.total_seconds() / 3600


def due_time(history: list[tuple[datetime, str]], target_hours: float, until: datetime) -> datetime | None:
    """When the clock reaches `target_hours`. None while the clock is paused and the target is not yet reached."""
    left = timedelta(hours=target_hours)
    for i, (start, status) in enumerate(history):
        if start >= until:
            break
        is_current = i + 1 == len(history) or history[i + 1][0] >= until
        if status not in CLOCK_RUNS:
            continue
        span = None if is_current else history[i + 1][0] - start
        if span is None or span >= left:
            return start + left
        left -= span
    return None


@dataclass
class SlaState:
    priority: str
    first_response_due: datetime
    first_response_at: datetime | None
    first_response: str        # met / breached / on_track / at_risk
    resolution_due: datetime | None
    resolution_hours: float    # clock hours used so far (or in total when resolved)
    resolution: str            # met / breached / on_track / at_risk / paused / cancelled


def _running_state(used: float, target: float) -> str:
    if used > target:
        return "breached"
    if used >= target * sla_config()["at_risk_ratio"]:
        return "at_risk"
    return "on_track"


def sla_state(case: dict, now: datetime) -> SlaState:
    """SLA status of one case at time `now`, from its own timestamps only."""
    history = [(datetime.fromisoformat(h["at"]), h["status"]) for h in case["status_history"]]
    history = [h for h in history if h[0] <= now]
    created = datetime.fromisoformat(case["created_on"])
    priority = priority_for(case["labels"]["urgency"])
    targets = sla_config()["targets_hours"][priority]

    agent_msgs = [datetime.fromisoformat(m["at"]) for m in case["messages"] if m["author"] == "agent"]
    agent_msgs = [t for t in agent_msgs if t <= now]
    first_at = min(agent_msgs) if agent_msgs else None
    fr_due = created + timedelta(hours=targets["first_response"])
    if first_at is not None:
        fr = "met" if first_at <= fr_due else "breached"
    else:
        fr = _running_state((now - created).total_seconds() / 3600, targets["first_response"])

    current = history[-1][1]
    used = running_hours(history, now)
    res_due = due_time(history, targets["resolution"], now)
    if current == "cancelled":
        res = "cancelled"
    elif current in ("resolved", "closed"):
        res = "met" if used <= targets["resolution"] else "breached"
    elif current == "waiting_on_customer" and used <= targets["resolution"]:
        res = "paused"
    else:
        res = _running_state(used, targets["resolution"])
    return SlaState(priority, fr_due, first_at, fr, res_due, round(used, 2), res)
