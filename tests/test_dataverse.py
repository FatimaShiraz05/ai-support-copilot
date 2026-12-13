"""Phase 2: simulated Entra ID + Dataverse, the client, field mapping, least privilege, retries, secrets."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from supportdesk.dataverse import AuditLog, DataverseClient, DataverseError, Settings
from supportdesk.mapping import MappingError, from_dataverse, mapping, to_dataverse
from supportdesk.sim import ORG_URL, READER_APP_ID, TENANT, create_app
from tools.check_dataverse import expected, run

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))["cases"]
SECRET = "test-secret-123-do-not-log"
COLS = mapping()["read_columns"]


class FakeTime:
    """One clock shared by the simulator and the client; sleep moves it forward."""

    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make(roles=("incident.read", "contact.read"), clock=None, **sim_kwargs):
    clock = clock or FakeTime()
    apps = {READER_APP_ID: {"secret": SECRET, "roles": list(roles)}}
    sim = create_app(CASES, apps=apps, clock=clock, **sim_kwargs)
    http = TestClient(sim)
    settings = Settings(TENANT, READER_APP_ID, SECRET, ORG_URL, authority="http://testserver")
    client = DataverseClient(settings, http, base_url="http://testserver", audit=AuditLog(None),
                             sleep=clock.sleep, clock=clock)
    return client, sim, clock


# ---------- mapping ----------

def test_mapping_round_trip_all_cases():
    for c in CASES:
        got = from_dataverse(to_dataverse(c))
        for k, v in expected(c).items():
            assert got[k] == v, (c["case_id"], k)


def test_unknown_option_values_are_refused():
    rec = to_dataverse(CASES[0])
    with pytest.raises(MappingError, match="unknown statecode/statuscode"):
        from_dataverse({**rec, "statuscode": 999})
    with pytest.raises(MappingError, match="unknown ksa_category"):
        from_dataverse({**rec, "ksa_category": 1})
    with pytest.raises(MappingError, match="does not match urgency"):
        from_dataverse({**rec, "prioritycode": 3 if rec["prioritycode"] != 3 else 1})
    with pytest.raises(MappingError, match="title is empty"):
        from_dataverse({**rec, "title": ""})


# ---------- Entra ID ----------

def test_token_errors():
    _, sim, _ = make()
    http = TestClient(sim)
    url = f"/{TENANT}/oauth2/v2.0/token"
    form = {"grant_type": "client_credentials", "client_id": READER_APP_ID, "client_secret": SECRET,
            "scope": f"{ORG_URL}/.default"}
    assert http.post(url, data=form).status_code == 200
    assert http.post(url, data={**form, "client_secret": "nope"}).status_code == 401
    assert http.post(url, data={**form, "client_id": "unknown-app"}).status_code == 401
    assert http.post(url, data={**form, "scope": "https://other.crm.dynamics.com/.default"}).status_code == 400
    assert http.post(url, data={**form, "grant_type": "password"}).status_code == 400


def test_api_refuses_missing_or_forged_tokens():
    client, sim, _ = make()
    http = TestClient(sim)
    assert http.get("/api/data/v9.2/incidents").status_code == 401
    token = client._get_token()
    head, body, sig = token.split(".")
    forged = f"{head}.{body}.{sig[:-2]}AA"
    assert http.get("/api/data/v9.2/incidents", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_expired_token_is_refreshed_once():
    client, sim, clock = make(token_lifetime=600)
    client.whoami()
    clock.now += 601                 # token now expired at the server
    client._token_exp = clock.now + 3600  # pretend the client did not notice
    assert client.whoami()["UserId"]
    statuses = [s for (_, p, s) in sim.state.request_log if p.endswith("/WhoAmI")]
    assert statuses == [200, 401, 200]
    assert sum(p.endswith("/token") for (_, p, _) in sim.state.request_log) == 2


def test_token_is_reused_until_near_expiry():
    client, sim, clock = make(token_lifetime=3600)
    client.whoami()
    clock.now += 3000
    client.whoami()                  # 10 min left: reuse
    clock.now += 400
    client.whoami()                  # under 5 min left: refresh early
    assert sum(p.endswith("/token") for (_, p, _) in sim.state.request_log) == 2


# ---------- reading ----------

def test_paging_reads_every_case_once_in_order():
    client, _, _ = make()
    rows = list(client.iter_incidents(COLS, page_size=7))
    assert len(rows) == 60 and len({r["ticketnumber"] for r in rows}) == 60
    assert [r["modifiedon"] for r in rows] == sorted(r["modifiedon"] for r in rows)
    assert sum(e.get("records") is not None for e in client.audit.entries) == 9  # ceil(60 / 7)


def test_incremental_read():
    client, _, _ = make()
    rows = list(client.iter_incidents(["ticketnumber", "modifiedon"]))
    mark = rows[49]["modifiedon"]
    newer = list(client.iter_incidents(["ticketnumber", "modifiedon"], modified_after=mark))
    assert [r["ticketnumber"] for r in newer] == [r["ticketnumber"] for r in rows if r["modifiedon"] > mark]


def test_bad_queries_are_reported():
    client, _, _ = make()
    with pytest.raises(DataverseError, match="Could not find a property named 'phone'"):
        list(client.iter_incidents(["ticketnumber", "phone"]))
    with pytest.raises(DataverseError, match="404"):
        client.get_contact("00000000-0000-0000-0000-000000000000", ["fullname"])


# ---------- least privilege ----------

def test_secured_column_needs_its_own_privilege():
    client, _, _ = make()
    cid = to_dataverse(CASES[0])["_customerid_value"]
    assert client.get_contact(cid, ["fullname", "telephone1"])["telephone1"] is None
    client2, _, _ = make(roles=("incident.read", "contact.read", "contact.read_secured"))
    assert client2.get_contact(cid, ["telephone1"])["telephone1"].startswith("+60 11-0000 ")


def test_missing_role_and_writes_are_forbidden():
    client, sim, _ = make(roles=("incident.read",))
    with pytest.raises(DataverseError, match="403.*contact.read"):
        client.get_contact(to_dataverse(CASES[0])["_customerid_value"], ["fullname"])
    http = TestClient(sim)
    r = http.patch(f"/api/data/v9.2/incidents({to_dataverse(CASES[0])['incidentid']})", json={"title": "x"},
                   headers={"Authorization": f"Bearer {client._get_token()}"})
    assert r.status_code == 403 and "incident.write" in r.json()["error"]["message"]


# ---------- failures and retries ----------

def test_retries_honour_retry_after():
    client, _, clock = make(faults=[429, 503])
    rows = list(client.iter_incidents(["ticketnumber"]))
    assert len(rows) == 60
    assert clock.slept == [1.0, 2.0]  # 429 sends Retry-After: 1; the 503 has none, so back off 2**1


def test_backoff_without_retry_after():
    client, _, clock = make(faults=[502, 504])
    rows = list(client.iter_incidents(["ticketnumber"]))
    assert len(rows) == 60
    assert clock.slept == [1.0, 2.0]  # 2**0, 2**1


def test_gives_up_after_max_retries():
    client, _, clock = make(faults=[503] * 10)
    with pytest.raises(DataverseError, match="503"):
        list(client.iter_incidents(["ticketnumber"]))
    assert len(clock.slept) == 4


def test_service_protection_limit():
    client, _, clock = make(rate_limit=(3, 60))
    for _ in range(3):
        client.get_contact(to_dataverse(CASES[0])["_customerid_value"], ["fullname"])
    client.get_contact(to_dataverse(CASES[0])["_customerid_value"], ["fullname"])  # 4th: 429, waits, succeeds
    assert len(clock.slept) == 1 and clock.slept[0] > 0
    assert [e["status"] for e in client.audit.entries if e["action"] == "GET"][-2:] == [429, 200]


# ---------- secrets and audit ----------

def test_secret_never_leaks():
    client, _, _ = make()
    run(client, CASES)
    assert SECRET not in json.dumps(client.audit.entries)
    assert SECRET not in repr(client.s)
    bad = Settings(TENANT, READER_APP_ID, "wrong-" + SECRET, ORG_URL, authority="http://testserver")
    _, sim, _ = make()
    c2 = DataverseClient(bad, TestClient(sim), base_url="http://testserver")
    with pytest.raises(DataverseError) as err:
        c2.whoami()
    assert SECRET not in str(err.value) and err.value.status == 401


def test_audit_has_no_customer_data():
    client, _, _ = make()
    run(client, CASES)
    text = json.dumps(client.audit.entries)
    assert "(fictional)" not in text and "@example.com" not in text and "KSA-" not in text
    assert {"at", "actor", "action", "status"} <= set(client.audit.entries[0])


def test_settings_from_env_lists_missing_names(monkeypatch):
    for k in ("DATAVERSE_TENANT", "DATAVERSE_CLIENT_ID", "DATAVERSE_CLIENT_SECRET", "DATAVERSE_URL"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="DATAVERSE_CLIENT_SECRET"):
        Settings.from_env()


def test_full_connection_check_passes():
    client, _, _ = make()
    r = run(client, CASES)
    assert r["records"] == 60 and r["mismatches"] == []
    assert r["incremental"]["count"] == r["incremental"]["expected"]
    assert r["contact_phone"] is None and r["write"] == "refused 403"
