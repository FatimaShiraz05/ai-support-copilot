"""Checks on the fictional case set (data/cases.json) and the baseline report."""

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import pytest

from supportdesk.rules import check_history, intents_for, taxonomy
from tools.baseline import baseline, to_markdown
from tools.make_cases import build, urgency_rule

ROOT = Path(__file__).resolve().parent.parent
DATA = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))
CASES = DATA["cases"]


def test_file_is_exactly_what_the_generator_makes():
    # nobody hand-edited the data: same seed gives the same file
    assert build() == DATA


def test_size_and_scope():
    assert len(CASES) == 60
    assert {c["queue"] for c in CASES} == {"orders-support"}
    assert Counter(c["labels"]["category"] for c in CASES) == {"delivery_issue": 30, "refund_return": 30}
    assert len({c["case_id"] for c in CASES}) == 60


def test_labels_follow_the_taxonomy():
    tax = taxonomy()
    for c in CASES:
        lab = c["labels"]
        assert lab["intent"] in intents_for(lab["category"]), c["case_id"]
        assert lab["urgency"] in tax["urgency"]
        assert lab["sentiment"] in tax["sentiment"]
        assert c["channel"] in tax["channels"]
    used = {c["labels"]["intent"] for c in CASES}
    assert used == set().union(*(intents_for(k) for k in tax["categories"]))  # all 8 intents appear


def test_urgency_matches_the_written_rule():
    for c in CASES:
        expected = urgency_rule(c["labels"]["intent"], c["order"]["value_myr"], c["contact_count"],
                                "safety" in c["flags"])
        assert c["labels"]["urgency"] == expected, c["case_id"]


def test_every_case_follows_the_lifecycle():
    now = datetime.fromisoformat(DATA["generated_for_now"])
    for c in CASES:
        hist = [(datetime.fromisoformat(h["at"]), h["status"]) for h in c["status_history"]]
        check_history(hist)
        assert hist[-1][0] <= now
        assert all(datetime.fromisoformat(m["at"]) <= now for m in c["messages"])
        assert c["messages"][0]["author"] == "customer"
        assert c["created_on"] == c["status_history"][0]["at"]


def test_every_status_and_edge_case_is_present():
    last = Counter(c["status_history"][-1]["status"] for c in CASES)
    for status in ("new", "in_progress", "waiting_on_customer", "resolved", "closed", "cancelled"):
        assert last[status] >= 1, status
    flags = Counter(f for c in CASES for f in c["flags"])
    assert flags["prompt_injection"] == 2 and flags["safety"] == 1 and flags["contains_contact_details"] >= 5
    assert sum(c["language"] == "ms-en" for c in CASES) >= 10  # Malay/English mix for phase 5 tests


def test_people_are_fictional():
    for c in CASES:
        assert c["customer"]["name"].endswith("(fictional)")
        assert c["customer"]["email"].endswith("@example.com")
        assert c["owner"] is None or c["owner"].endswith("(fictional)")
        text = " ".join(m["text"] for m in c["messages"])
        for email in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
            assert email.endswith("@example.com"), email
        for phone in re.findall(r"\+60[\d -]{8,}", text):
            assert phone.startswith("+60 11-0000 "), phone


@pytest.fixture(scope="module")
def base():
    return baseline(DATA)


def test_baseline_adds_up(base):
    assert base["cases"] == sum(base["by_status"].values()) == 60
    fr = base["first_response"]
    assert fr["answered"] + fr["waiting_for_first_reply"] == 60
    op = base["open"]
    assert op["count"] == sum(op["by_priority"].values())
    assert op["count"] + base["resolution"]["finished"] + base["by_status"].get("cancelled", 0) == 60


def test_baseline_file_is_current(base):
    assert (ROOT / "docs" / "BASELINE.md").read_text(encoding="utf-8") == to_markdown(base)
