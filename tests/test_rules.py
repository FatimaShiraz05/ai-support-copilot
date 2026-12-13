"""Lifecycle and SLA clock rules, on hand-made timelines with known answers."""

from datetime import datetime, timedelta, timezone

import pytest

from supportdesk.rules import (
    LifecycleError,
    check_history,
    due_time,
    priority_for,
    running_hours,
    sla_state,
)

MYT = timezone(timedelta(hours=8))


def t(hour: int, minute: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=MYT)


# new 10:00 -> in_progress 11:00 -> waiting 13:00 -> in_progress 17:00
PAUSED = [(t(10), "new"), (t(11), "in_progress"), (t(13), "waiting_on_customer"), (t(17), "in_progress")]


def test_valid_lifecycle_passes():
    check_history(PAUSED + [(t(18), "resolved"), (t(20), "closed")])


@pytest.mark.parametrize("history, message", [
    ([(t(10), "in_progress")], "must start as 'new'"),
    ([(t(10), "new"), (t(11), "resolved")], "'new' cannot change to 'resolved'"),
    ([(t(10), "new"), (t(11), "cancelled"), (t(12), "in_progress")], "'cancelled' cannot change"),
    ([(t(10), "new"), (t(9), "in_progress")], "earlier than the step before"),
    ([(t(10), "new"), (t(11), "in_progress"), (t(12), "done")], "unknown status 'done'"),
    ([], "empty status history"),
])
def test_bad_lifecycle_is_refused(history, message):
    with pytest.raises(LifecycleError, match=message):
        check_history(history)


def test_reopen_only_inside_window():
    base = [(t(10, day=1), "new"), (t(11, day=1), "in_progress"), (t(12, day=1), "resolved")]
    check_history(base + [(t(12, day=8), "in_progress")])          # exactly 7 days: allowed
    with pytest.raises(LifecycleError, match="reopen after 7 days"):
        check_history(base + [(t(13, day=8), "in_progress")])      # 7 days + 1 hour


def test_clock_pauses_while_waiting_on_customer():
    # running: 10-13 (3h), paused 13-17, running 17-19 (2h) = 5h
    assert running_hours(PAUSED, t(19)) == 5
    assert running_hours(PAUSED, t(15)) == 3
    assert running_hours(PAUSED, t(10, 30)) == 0.5


def test_due_time_moves_with_the_pause():
    assert due_time(PAUSED, 2, t(19)) == t(12)       # reached before the pause
    assert due_time(PAUSED, 4, t(19)) == t(18)       # 3h before pause + 1h after 17:00
    assert due_time(PAUSED, 4, t(15)) is None        # paused right now, 1h still left


def test_priority_mapping():
    assert [priority_for(u) for u in ("urgent", "high", "normal", "low")] == ["P1", "P2", "P3", "P4"]


def _case(urgency, history, agent_replies=()):
    return {
        "created_on": history[0][0].isoformat(),
        "labels": {"urgency": urgency},
        "status_history": [{"at": a.isoformat(), "status": s} for a, s in history],
        "messages": [{"at": history[0][0].isoformat(), "author": "customer", "text": "x"}]
        + [{"at": a.isoformat(), "author": "agent", "text": "y"} for a in agent_replies],
    }


def test_first_response_met_and_breached():
    # P1: first response within 1h
    ok = sla_state(_case("urgent", [(t(10), "new"), (t(10, 50), "in_progress")], [t(10, 50)]), t(12))
    late = sla_state(_case("urgent", [(t(10), "new"), (t(11, 10), "in_progress")], [t(11, 10)]), t(12))
    assert (ok.priority, ok.first_response) == ("P1", "met")
    assert late.first_response == "breached"
    assert ok.first_response_due == t(11)


def test_first_response_running_states():
    # P2: 4h target, at risk from 3h (75%)
    case = _case("high", [(t(10), "new")])
    assert sla_state(case, t(12)).first_response == "on_track"
    assert sla_state(case, t(13)).first_response == "at_risk"
    assert sla_state(case, t(14, 1)).first_response == "breached"


def test_resolution_states():
    # P3: 48h resolution target
    hist = [(t(10, day=10), "new"), (t(11, day=10), "in_progress")]
    case = _case("normal", hist, [t(11, day=10)])
    assert sla_state(case, t(10, day=11)).resolution == "on_track"   # 24h used
    assert sla_state(case, t(22, day=11)).resolution == "at_risk"    # 36h used = 75%
    assert sla_state(case, t(11, day=12)).resolution == "breached"   # 49h used
    s = sla_state(case, t(10, day=11))
    assert s.resolution_due == t(10, day=12)


def test_resolved_paused_and_cancelled():
    resolved = _case("urgent", [(t(10), "new"), (t(10, 30), "in_progress"), (t(17), "resolved")], [t(10, 30)])
    assert sla_state(resolved, t(23)).resolution == "met"            # 7h used of 8h
    late = _case("urgent", [(t(10), "new"), (t(10, 30), "in_progress"), (t(19), "resolved")], [t(10, 30)])
    assert sla_state(late, t(23)).resolution == "breached"           # 9h used
    waiting = _case("high", PAUSED[:3], [t(11)])
    assert sla_state(waiting, t(15)).resolution == "paused"
    cancelled = _case("low", [(t(10), "new"), (t(10, 30), "cancelled")])
    assert sla_state(cancelled, t(12)).resolution == "cancelled"


def test_future_events_are_ignored():
    case = _case("urgent", [(t(10), "new"), (t(11), "in_progress"), (t(13), "resolved")], [t(11)])
    s = sla_state(case, t(12))  # at 12:00 the case is not resolved yet
    assert s.resolution == "on_track" and s.resolution_hours == 2
