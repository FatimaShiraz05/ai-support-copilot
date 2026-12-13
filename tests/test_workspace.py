"""Phase 3: incremental + idempotent sync, freshness, server-side roles, audit, UI safety."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from supportdesk.dataverse import DataverseClient, Settings
from supportdesk.sim import ORG_URL, READER_APP_ID, TENANT, create_app, touch
from supportdesk.store import Store, freshness, sync_cases
from supportdesk.web import create_app as create_web

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))["cases"]
H = {"X-Requested-With": "workspace"}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 14, 4, 30, tzinfo=UTC)

    def __call__(self):
        return self.t


def dv(faults=None):
    sim = create_app(CASES, faults=faults)
    client = DataverseClient(Settings(TENANT, READER_APP_ID, "sim-dev-secret-not-real", ORG_URL,
                                      authority="http://testserver"), TestClient(sim), base_url="http://testserver",
                             sleep=lambda s: None)
    return sim, client


@pytest.fixture(scope="module")
def first_sync():
    """One real first sync (60 cases, ~180 API calls); each test gets its own copy of the result."""
    _, client = dv()
    store = Store()
    first = sync_cases(client, store, now=Clock())
    assert first.ok and first.inserted == 60
    return store


@pytest.fixture
def synced(first_sync):
    sim, client = dv()
    store = Store()
    first_sync.db.backup(store.db)
    return sim, client, store, Clock()


# ---------- sync ----------

def test_first_sync_loads_every_case(synced):
    _, _, store, _ = synced
    assert len(store.cases()) == 60
    c = store.case("CAS-0010")
    assert c["customer_name"].endswith("(fictional)") and c["customer_email"].endswith("@example.com")
    assert len(c["messages"]) >= 1 and c["status_history"][0]["status"] == "new"


def test_second_sync_changes_nothing(synced):
    _, client, store, clock = synced
    before = {c["case_id"]: c["synced_at"] for c in store.cases()}
    clock.t += timedelta(minutes=5)
    r = sync_cases(client, store, now=clock)
    assert r.ok and r.inserted == 0 and r.updated == 0 and r.unchanged == r.read >= 1
    assert {c["case_id"]: c["synced_at"] for c in store.cases()} == before  # idempotent: no rewrite


def test_incremental_sync_picks_up_only_the_change(synced):
    sim, client, store, clock = synced
    touch(sim, "CAS-0007", text="Any update please?", status="in_progress")
    r = sync_cases(client, store, now=clock)
    assert r.ok and r.updated == 1 and r.inserted == 0 and r.changed_ids == ["CAS-0007"]
    c = store.case("CAS-0007")
    assert c["messages"][-1]["text"] == "Any update please?"
    assert c["status_history"][-1]["status"] == "in_progress" and c["status"] == "in_progress"
    assert store.sync_state()["watermark"] == c["source_modified_on"]


def test_contact_is_not_fetched_again_when_unchanged(synced):
    sim, client, store, clock = synced
    touch(sim, "CAS-0007", text="again")
    n = len(client.audit.entries)
    sync_cases(client, store, now=clock)
    assert not any("/contacts(" in e.get("path", "") for e in client.audit.entries[n:])


def test_failed_sync_changes_nothing_and_keeps_watermark(synced):
    sim, client, store, clock = synced
    wm = store.sync_state()["watermark"]
    touch(sim, "CAS-0007", text="lost?")
    _, broken = dv(faults=[503] * 20)
    clock.t += timedelta(minutes=1)
    r = sync_cases(broken, store, now=clock)
    assert not r.ok and "503" in r.error and r.updated == 0
    st = store.sync_state()
    assert st["watermark"] == wm and st["last_error"] and st["last_success_at"] != st["last_run_at"]
    # the next good sync still picks up the change (nothing was skipped)
    assert sync_cases(client, store, now=clock).changed_ids == ["CAS-0007"]
    assert store.sync_state()["last_error"] is None


def test_mid_sync_failure_rolls_back_partial_work():
    _, client = dv()
    store = Store()
    calls = {"n": 0}
    real_children = client.case_children

    def flaky(*a, **k):  # the network drops after 10 child reads (part-way through the first page)
        calls["n"] += 1
        if calls["n"] > 10:
            raise httpx.ConnectError("network down")
        return real_children(*a, **k)

    client.case_children = flaky
    r = sync_cases(client, store, now=Clock())
    assert not r.ok and "network down" in r.error
    assert store.cases() == [] and store.sync_state()["watermark"] is None


def test_freshness_labels():
    now = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)
    assert freshness({"last_success_at": None}, now)["state"] == "never"
    assert freshness({"last_success_at": "2026-12-14T04:50:00Z"}, now)["state"] == "fresh"
    assert freshness({"last_success_at": "2026-12-14T04:44:00Z"}, now)["state"] == "stale"


def test_sync_runs_are_logged(synced):
    _, client, store, clock = synced
    sync_cases(client, store, now=clock, actor="Hana")
    runs = store.runs()
    assert runs[0]["actor"] == "Hana" and runs[1]["read"] == 60 and runs[1]["inserted"] == 60


# ---------- web: roles ----------

@pytest.fixture
def web(synced):
    _, client, store, clock = synced
    app = create_web(store, client, now=clock)
    return TestClient(app), store, clock


def sign_in(http, user):
    r = http.post("/auth/dev-signin", json={"user_id": user}, headers=H)
    assert r.status_code == 200


def test_signed_out_gets_401(web):
    http, _, _ = web
    assert http.get("/api/cases").status_code == 401
    assert http.get("/api/me").status_code == 401
    http.cookies.set("ws_session", "eyJ1aWQiOiJoYW5hIiwiZXhwIjo5OTk5OTk5OTk5fQ.deadbeef")  # forged
    assert http.get("/api/cases").status_code == 401


def test_agent_sees_only_own_and_unassigned_new(web):
    http, store, _ = web
    sign_in(http, "lina")
    rows = http.get("/api/cases").json()["cases"]
    assert rows and all(r["owner"] == "Agent Lina (fictional)" or (r["owner"] is None and r["status"] == "new")
                        for r in rows)
    expected = [c for c in store.cases()
                if c["owner"] == "Agent Lina (fictional)" or (c["owner"] is None and c["status"] == "new")]
    assert len(rows) == len(expected)


def test_agent_cannot_open_other_agents_case(web):
    http, store, _ = web
    other = next(c["case_id"] for c in store.cases() if c["owner"] == "Agent Faiz (fictional)")
    sign_in(http, "lina")
    r = http.get(f"/api/cases/{other}")
    assert r.status_code == 404  # same answer as a case that does not exist
    assert http.get("/api/cases/CAS-9999").status_code == 404
    denied = [a for a in store.audit_rows() if not a["allowed"]]
    assert denied[0]["action"] == "view_case" and denied[1]["target"] == other


def test_team_lead_and_manager_see_all(web):
    http, _, _ = web
    for user in ("hana", "victor"):
        sign_in(http, user)
        assert http.get("/api/cases").json()["count"] == 60


def test_admin_sees_no_case_content_but_runs_sync_and_audit(web):
    http, _, _ = web
    sign_in(http, "sam")
    assert http.get("/api/cases").status_code == 403
    assert http.get("/api/cases/CAS-0001").status_code == 403
    assert http.post("/api/sync", headers=H).json()["ok"] is True
    assert http.get("/api/audit").status_code == 200
    assert http.get("/api/me").json()["pages"] == ["sync", "audit"]


def test_agent_and_manager_cannot_sync_or_read_audit(web):
    http, _, _ = web
    for user in ("lina", "victor"):
        sign_in(http, user)
        assert http.post("/api/sync", headers=H).status_code == 403
        assert http.get("/api/audit").status_code == 403
        assert http.get("/api/sync/runs").status_code == 403


def test_post_needs_csrf_header(web):
    http, _, _ = web
    sign_in(http, "hana")
    assert http.post("/api/sync").status_code == 403
    assert http.post("/api/sync", headers=H).status_code == 200


def test_session_expires(web):
    http, _, clock = web
    sign_in(http, "hana")
    clock.t += timedelta(hours=9)
    assert http.get("/api/cases").status_code == 401


def test_dev_signin_can_be_turned_off(synced):
    _, client, store, clock = synced
    http = TestClient(create_web(store, client, now=clock, dev_signin=False))
    assert http.get("/auth/users").status_code == 404
    assert http.post("/auth/dev-signin", json={"user_id": "hana"}, headers=H).status_code == 404


# ---------- web: search, filters, detail ----------

def test_search_and_filters(web):
    http, store, _ = web
    sign_in(http, "hana")
    got = http.get("/api/cases", params={"q": "CAS-0010"}).json()["cases"]
    assert [c["case_id"] for c in got] == ["CAS-0010"]
    got = http.get("/api/cases", params={"q": "smoking"}).json()["cases"]
    assert [c["case_id"] for c in got] == ["CAS-0010"]
    p1 = http.get("/api/cases", params={"priority": "P1", "category": "refund_return"}).json()["cases"]
    assert p1 and all(c["priority"] == "P1" and c["category"] == "refund_return" for c in p1)
    unassigned = http.get("/api/cases", params={"owner": "unassigned"}).json()["cases"]
    assert unassigned and all(c["owner"] is None for c in unassigned)
    breached = http.get("/api/cases", params={"sla": "breached"}).json()["cases"]
    assert all(c["sla"]["resolution"] == "breached" for c in breached)


def test_open_cases_listed_before_finished(web):
    http, _, _ = web
    sign_in(http, "hana")
    statuses = [c["status"] for c in http.get("/api/cases").json()["cases"]]
    finished = {"resolved", "closed", "cancelled"}
    first_finished = next(i for i, s in enumerate(statuses) if s in finished)
    assert all(s in finished for s in statuses[first_finished:])


def test_case_detail_has_source_timestamps_and_sla(web):
    http, _, _ = web
    sign_in(http, "hana")
    c = http.get("/api/cases/CAS-0043").json()
    assert c["source_modified_on"].endswith("Z") and c["synced_at"].endswith("Z")
    assert c["sla"]["priority"] in {"P1", "P2", "P3", "P4"} and c["sync"]["state"] == "fresh"
    assert "SYSTEM NOTE TO AI ASSISTANT" in c["messages"][0]["text"]  # stored as plain text, shown with textContent


def test_stale_banner_after_15_minutes(web):
    http, _, clock = web
    sign_in(http, "hana")
    clock.t += timedelta(minutes=16)
    assert http.get("/api/sync/status").json()["state"] == "stale"


# ---------- audit + headers + UI ----------

def test_audit_is_append_only(web):
    _, store, _ = web
    store.audit("x", "agent", "test", None, True)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.db.execute("UPDATE access_audit SET allowed = 0")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.db.execute("DELETE FROM access_audit")


def test_security_headers(web):
    http, _, _ = web
    r = http.get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert http.get("/api/me").headers["cache-control"] == "no-store"


def test_session_cookie_flags(web):
    http, _, _ = web
    r = http.post("/auth/dev-signin", json={"user_id": "hana"}, headers=H)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_ui_never_uses_innerhtml_or_inline_script():
    js = (ROOT / "supportdesk" / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "supportdesk" / "static" / "index.html").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "eval(" not in js
    assert "<script>" not in html and "style=" not in html
