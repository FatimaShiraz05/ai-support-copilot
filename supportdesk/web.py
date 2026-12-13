"""Agent workspace API + static UI (phase 3).

Every permission is checked here on the server; the UI only hides what the server would refuse anyway.

Run (with the simulator on :8830):  python -m supportdesk.web   -> http://127.0.0.1:8840
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .rules import CONFIG, sla_state
from .store import Store, freshness, iso, sync_cases, utc_now

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "ws_session"
SESSION_HOURS = 8
CASE_ROLES = {"agent", "team_lead", "manager"}
SYNC_ROLES = {"team_lead", "admin"}
SLA_ORDER = {"breached": 0, "at_risk": 1, "on_track": 2, "paused": 3, "met": 4, "cancelled": 5}
PRIORITY_ORDER = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
FINISHED = {"resolved", "closed", "cancelled"}


def load_users() -> dict:
    return json.loads((CONFIG / "users.json").read_text(encoding="utf-8"))


def demo_now_default() -> datetime:
    data = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))
    return datetime.fromisoformat(data["generated_for_now"])


def create_app(store: Store, client=None, *, users: dict | None = None, session_key: bytes | None = None,
               now: Callable[[], datetime] = utc_now, sla_now: Callable[[], datetime] | None = None,
               dev_signin: bool = True) -> FastAPI:
    """client: DataverseClient used by 'Sync now'. sla_now: the time the SLA clocks are shown at
    (default: the demo time of the fictional data set, because the data does not move)."""
    users = users or load_users()
    by_id = {u["id"]: u for u in users["users"]}
    key = session_key or secrets.token_bytes(32)
    if sla_now is None:
        fixed = demo_now_default()
        sla_now = lambda: fixed  # noqa: E731

    app = FastAPI(title="Support workspace (fictional data)", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    # ---------- security headers ----------
    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api") or request.url.path.startswith("/auth"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ---------- sessions ----------
    def sign(payload: dict) -> str:
        body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        sig = hmac.new(key, body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def session(request: Request) -> dict | None:
        raw = request.cookies.get(COOKIE, "")
        if "." not in raw:
            return None
        body, sig = raw.rsplit(".", 1)
        if not hmac.compare_digest(hmac.new(key, body.encode(), hashlib.sha256).hexdigest(), sig):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except ValueError:
            return None
        if data.get("exp", 0) < now().timestamp() or data.get("uid") not in by_id:
            return None
        return by_id[data["uid"]]

    def deny(user: dict | None, action: str, target: str | None, status: int, message: str) -> JSONResponse:
        if user:
            store.audit(user["name"], user["role"], action, target, False, now())
        return JSONResponse({"error": message}, status_code=status)

    def need(request: Request, roles: set[str], action: str, target: str | None = None):
        user = session(request)
        if user is None:
            return None, JSONResponse({"error": "sign in first"}, status_code=401)
        if user["role"] not in roles:
            return user, deny(user, action, target, 403, f"role '{user['role']}' may not {action}")
        if request.method == "POST" and request.headers.get("x-requested-with") != "workspace":
            return user, deny(user, action, target, 403, "missing X-Requested-With header")
        return user, None

    # ---------- case visibility (the single rule used by list AND detail) ----------
    def visible(user: dict, case: dict) -> bool:
        if user["role"] in ("team_lead", "manager"):
            return True
        if user["role"] == "agent":
            return case["owner"] == user["name"] or (case["owner"] is None and case["status"] == "new")
        return False

    def sla_view(case: dict, timeline: dict) -> dict:
        s = sla_state({"created_on": case["created_on"], "labels": {"urgency": case["urgency"]},
                       "status_history": timeline["status_history"], "messages": timeline["messages"]}, sla_now())
        return {"priority": s.priority, "first_response": s.first_response,
                "first_response_due": iso(s.first_response_due), "resolution": s.resolution,
                "resolution_due": iso(s.resolution_due) if s.resolution_due else None,
                "resolution_hours": s.resolution_hours}

    def summary(case: dict, timeline: dict) -> dict:
        age = (sla_now() - datetime.fromisoformat(case["created_on"])).total_seconds() / 3600
        return {k: case[k] for k in ("case_id", "title", "status", "priority", "urgency", "category", "channel",
                                     "owner", "customer_name", "created_on", "source_modified_on", "synced_at")} | {
            "age_hours": round(max(age, 0), 1), "sla": sla_view(case, timeline)}

    # ---------- auth ----------
    @app.get("/auth/users")
    def dev_users():
        if not dev_signin:
            return JSONResponse({"error": "dev sign-in is off; use Microsoft Entra ID"}, status_code=404)
        return [{"id": u["id"], "name": u["name"], "role": u["role"]} for u in users["users"]]

    @app.post("/auth/dev-signin")
    async def dev_sign_in(request: Request):
        if not dev_signin:
            return JSONResponse({"error": "dev sign-in is off"}, status_code=404)
        body = await request.json()
        user = by_id.get(str(body.get("user_id")))
        if user is None:
            return JSONResponse({"error": "unknown user"}, status_code=400)
        store.audit(user["name"], user["role"], "sign_in", None, True, now())
        resp = JSONResponse({"ok": True})
        resp.set_cookie(COOKIE, sign({"uid": user["id"], "exp": now().timestamp() + SESSION_HOURS * 3600}),
                        httponly=True, samesite="strict", secure=request.url.scheme == "https",
                        max_age=SESSION_HOURS * 3600)
        return resp

    @app.post("/auth/signout")
    def sign_out():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE)
        return resp

    @app.get("/api/me")
    def me(request: Request):
        user = session(request)
        if user is None:
            return JSONResponse({"error": "sign in first"}, status_code=401)
        return {"name": user["name"], "role": user["role"], "pages": users["pages"][user["role"]],
                "sla_shown_at": iso(sla_now())}

    # ---------- cases ----------
    @app.get("/api/cases")
    def list_cases(request: Request, q: str = "", status: str = "", priority: str = "", category: str = "",
                   sla: str = "", owner: str = ""):
        user, err = need(request, CASE_ROLES, "list_cases")
        if err:
            return err
        timelines = store.timelines()
        out = []
        needle = q.strip().lower()
        for c in store.cases():
            if not visible(user, c):
                continue
            if needle and needle not in f"{c['case_id']} {c['title']} {c['description']} {c['customer_name']}".lower():
                continue
            if status and c["status"] != status or priority and c["priority"] != priority:
                continue
            if category and c["category"] != category:
                continue
            if owner == "me" and c["owner"] != user["name"] or owner == "unassigned" and c["owner"] is not None:
                continue
            row = summary(c, timelines.get(c["case_id"], {"messages": [], "status_history": []}))
            if sla and row["sla"]["resolution"] != sla:
                continue
            out.append(row)
        # open work first (most urgent SLA, then priority, then oldest), finished cases after
        out.sort(key=lambda r: (r["status"] in FINISHED, SLA_ORDER.get(r["sla"]["resolution"], 9),
                                PRIORITY_ORDER[r["priority"]], r["created_on"]))
        store.audit(user["name"], user["role"], "list_cases", f"{len(out)} rows", True, now())
        return {"cases": out, "count": len(out), "sync": freshness(store.sync_state(), now())}

    @app.get("/api/cases/{case_id}")
    def get_case(case_id: str, request: Request):
        user, err = need(request, CASE_ROLES, "view_case", case_id)
        if err:
            return err
        case = store.case(case_id)
        if case is None or not visible(user, case):
            # same answer for "does not exist" and "not yours", so ids cannot be probed
            return deny(user, "view_case", case_id, 404, "case not found")
        store.audit(user["name"], user["role"], "view_case", case_id, True, now())
        timeline = {"messages": case["messages"], "status_history": case["status_history"]}
        return summary(case, timeline) | {
            "description": case["description"], "customer_email": case["customer_email"],
            "order_id": case["order_id"], "order_value_myr": case["order_value_myr"], "queue": case["queue"],
            "messages": case["messages"], "status_history": case["status_history"],
            "dataverse_id": case["dataverse_id"], "sync": freshness(store.sync_state(), now())}

    # ---------- sync ----------
    @app.get("/api/sync/status")
    def sync_status(request: Request):
        if session(request) is None:
            return JSONResponse({"error": "sign in first"}, status_code=401)
        return freshness(store.sync_state(), now())

    @app.get("/api/sync/runs")
    def sync_runs(request: Request):
        user, err = need(request, SYNC_ROLES, "view_sync_runs")
        if err:
            return err
        return {"runs": store.runs(20), "status": freshness(store.sync_state(), now())}

    @app.post("/api/sync")
    def run_sync(request: Request):
        user, err = need(request, SYNC_ROLES, "run_sync")
        if err:
            return err
        if client is None:
            return JSONResponse({"error": "no Dataverse client configured"}, status_code=503)
        if not store.lock.acquire(blocking=False):
            return JSONResponse({"error": "a sync is already running"}, status_code=409)
        try:
            res = sync_cases(client, store, now=now, actor=user["name"])
        finally:
            store.lock.release()
        store.audit(user["name"], user["role"], "run_sync", f"read {res.read}, changed {len(res.changed_ids)}", res.ok, now())
        body = {"ok": res.ok, "read": res.read, "inserted": res.inserted, "updated": res.updated,
                "unchanged": res.unchanged, "changed": res.changed_ids, "error": res.error}
        return JSONResponse(body, status_code=200 if res.ok else 502)

    # ---------- audit ----------
    @app.get("/api/audit")
    def audit(request: Request):
        user, err = need(request, {"admin"}, "view_audit")
        if err:
            return err
        return {"rows": store.audit_rows(200)}

    # ---------- UI ----------
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app


def main() -> None:
    import httpx
    import uvicorn

    from .dataverse import AuditLog, DataverseClient, Settings

    sim_url = os.environ.get("SIM_URL", "http://127.0.0.1:8830")
    defaults = {"DATAVERSE_TENANT": "ksa-dev-tenant", "DATAVERSE_CLIENT_ID": "11111111-2222-4333-8444-555555555555",
                "DATAVERSE_CLIENT_SECRET": "sim-dev-secret-not-real", "DATAVERSE_URL": "https://ksa-dev.crm5.dynamics.com",
                "ENTRA_AUTHORITY": sim_url}
    for k, v in defaults.items():
        os.environ.setdefault(k, v)
    settings = Settings.from_env()
    client = DataverseClient(settings, httpx.Client(timeout=30), base_url=sim_url,
                             audit=AuditLog(ROOT / "data" / "audit" / "dataverse.jsonl"))
    store = Store(ROOT / "data" / "workspace.db")
    first = sync_cases(client, store, actor="startup")
    print(f"startup sync: ok={first.ok} read={first.read} inserted={first.inserted} updated={first.updated} error={first.error}")

    every = int(os.environ.get("SYNC_EVERY_SECONDS", "300"))

    def loop():
        while True:
            time.sleep(every)
            sync_cases(client, store, actor="scheduler")

    threading.Thread(target=loop, daemon=True).start()
    uvicorn.run(create_app(store, client), host="127.0.0.1", port=int(os.environ.get("WEB_PORT", "8840")))


if __name__ == "__main__":
    main()

