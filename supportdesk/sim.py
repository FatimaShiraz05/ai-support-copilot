"""Simulated Microsoft Entra ID token endpoint + Dataverse Web API (development only).

Behaves like the real services where the integration depends on it:
client-credentials tokens with expiry and audience, app roles (least privilege), OData $select / $filter /
paging with @odata.nextLink, a secured column, 401 / 403 / 400 / 404 errors in Dataverse format,
service-protection 429 with Retry-After, and injectable faults (429 / 503) for retry tests.

Run:  python -m supportdesk.sim   (http://127.0.0.1:8830)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse

from .mapping import FORMATTED, guid, mapping, to_dataverse

ROOT = Path(__file__).resolve().parent.parent
TENANT = "ksa-dev-tenant"
ORG_URL = "https://ksa-dev.crm5.dynamics.com"
API = "/api/data/v9.2"
READER_APP_ID = "11111111-2222-4333-8444-555555555555"  # fictional app registration
ROLES_READER = ["incident.read", "contact.read"]

INCIDENT_COLUMNS = set(mapping()["read_columns"]) | {"incidentid", f"_ownerid_value{FORMATTED}"}
CONTACT_COLUMNS = {"contactid", "fullname", "emailaddress1", "telephone1"}
SECURED = {"contacts": {"telephone1": "contact.read_secured"}}
FILTER_CLAUSE = re.compile(r"^(modifiedon|createdon) (gt|ge|lt|le) (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)$"
                           r"|^(statecode|prioritycode) eq (\d+)$|^ksa_queue eq '([\w-]+)'$")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def dv_error(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status, headers=headers)


def create_app(
    cases: list[dict] | None = None,
    apps: dict[str, dict] | None = None,
    clock: Callable[[], float] = time.time,
    token_lifetime: int = 3600,
    rate_limit: tuple[int, int] = (600, 300),
    faults: list[int] | None = None,
) -> FastAPI:
    """apps: client_id -> {"secret": ..., "roles": [...]}. faults: status codes returned by the next API calls."""
    if cases is None:
        cases = json.loads((ROOT / "data" / "cases.json").read_text(encoding="utf-8"))["cases"]
    if apps is None:
        apps = {READER_APP_ID: {"secret": os.environ.get("SIM_CLIENT_SECRET", "sim-dev-secret-not-real"),
                                "roles": ROLES_READER}}
    signing_key = secrets.token_bytes(32)
    incidents = sorted((to_dataverse(c) for c in cases), key=lambda r: (r["modifiedon"], r["ticketnumber"]))
    contacts = {}
    for c in cases:
        cid = guid("contact", c["customer"]["customer_id"])
        contacts[cid] = {"contactid": cid, "fullname": c["customer"]["name"], "emailaddress1": c["customer"]["email"],
                         "telephone1": "+60 11-0000 " + c["customer"]["customer_id"][-4:]}
    calls: dict[str, list[float]] = {}
    pending_faults = list(faults or [])

    app = FastAPI(title="Simulated Entra ID + Dataverse (fictional, dev only)")
    app.state.incidents = incidents
    app.state.request_log = []  # (method, path, status) for tests

    # ---------- Entra ID ----------
    @app.post(f"/{TENANT}/oauth2/v2.0/token")
    def token(grant_type: str = Form(...), client_id: str = Form(...), client_secret: str = Form(...),
              scope: str = Form(...)):
        reg = apps.get(client_id)
        if grant_type != "client_credentials":
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        if reg is None or not hmac.compare_digest(reg["secret"], client_secret):
            # same answer for unknown app and wrong secret
            return JSONResponse({"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided."},
                                status_code=401)
        if scope != f"{ORG_URL}/.default":
            return JSONResponse({"error": "invalid_scope"}, status_code=400)
        now = int(clock())
        claims = {"aud": ORG_URL, "iss": f"https://sts.windows.net/{TENANT}/", "appid": client_id,
                  "roles": reg["roles"], "iat": now, "exp": now + token_lifetime, "tid": TENANT}
        head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = _b64(json.dumps(claims).encode())
        sig = _b64(hmac.new(signing_key, f"{head}.{body}".encode(), hashlib.sha256).digest())
        return {"token_type": "Bearer", "expires_in": token_lifetime, "access_token": f"{head}.{body}.{sig}"}

    def claims_of(request: Request) -> dict | JSONResponse:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return dv_error(401, "0x80072560", "Bearer token missing", {"WWW-Authenticate": "Bearer"})
        try:
            head, body, sig = auth[7:].split(".")
            good = _b64(hmac.new(signing_key, f"{head}.{body}".encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(good, sig):
                raise ValueError("bad signature")
            claims = json.loads(_unb64(body))
        except ValueError:
            return dv_error(401, "0x80072560", "Invalid token", {"WWW-Authenticate": "Bearer error=\"invalid_token\""})
        if claims.get("aud") != ORG_URL:
            return dv_error(401, "0x80072560", "Token audience is not this environment")
        if claims.get("exp", 0) <= clock():
            return dv_error(401, "0x80072560", "Token expired", {"WWW-Authenticate": "Bearer error=\"invalid_token\""})
        return claims

    @app.middleware("http")
    async def log_calls(request: Request, call_next):
        response = await call_next(request)
        app.state.request_log.append((request.method, request.url.path, response.status_code))
        return response

    def gate(request: Request, need: str) -> dict | JSONResponse:
        """Auth, service protection, injected faults, then the role check."""
        claims = claims_of(request)
        if isinstance(claims, JSONResponse):
            return claims
        limit, window = rate_limit
        now = clock()
        recent = [t for t in calls.get(claims["appid"], []) if now - t < window]
        if len(recent) >= limit:
            retry = int(window - (now - recent[0])) + 1
            return dv_error(429, "0x80072322", "Number of requests exceeded the limit", {"Retry-After": str(retry)})
        calls[claims["appid"]] = recent + [now]
        if pending_faults:
            code = pending_faults.pop(0)
            headers = {"Retry-After": "1"} if code == 429 else None
            return dv_error(code, "0x80040216", f"Injected fault {code}", headers)
        if need not in claims.get("roles", []):
            return dv_error(403, "0x80040220", f"Principal {claims['appid']} is missing privilege {need}")
        return claims

    def select(row: dict, query: str | None, allowed: set[str], entity: str, roles: list[str]) -> dict | JSONResponse:
        cols = [c.strip() for c in query.split(",")] if query else sorted(allowed)
        unknown = [c for c in cols if c not in allowed]
        if unknown:
            return dv_error(400, "0x0", f"Could not find a property named '{unknown[0]}' on type 'Microsoft.Dynamics.CRM.{entity}'.")
        out = {}
        for c in cols:
            need = SECURED.get(entity + "s", {}).get(c)
            out[c] = row.get(c) if need is None or need in roles else None  # secured column: null without privilege
            if c == "_ownerid_value":
                out[f"_ownerid_value{FORMATTED}"] = row.get(f"_ownerid_value{FORMATTED}")
        return out

    def matches(row: dict, flt: str | None) -> bool | JSONResponse:
        if not flt:
            return True
        ok = True
        for clause in flt.split(" and "):
            m = FILTER_CLAUSE.match(clause.strip())
            if not m:
                return dv_error(400, "0x80060888", f"Unsupported $filter clause in simulator: {clause}")
            if m.group(1):
                field, op, value = m.group(1), m.group(2), m.group(3)
                a = row[field]
                ok &= {"gt": a > value, "ge": a >= value, "lt": a < value, "le": a <= value}[op]
            elif m.group(4):
                ok &= row[m.group(4)] == int(m.group(5))
            else:
                ok &= row["ksa_queue"] == m.group(6)
        return ok

    @app.get(f"{API}/WhoAmI")
    def whoami(request: Request):
        claims = claims_of(request)
        if isinstance(claims, JSONResponse):
            return claims
        return {"UserId": guid("applicationuser", claims["appid"]), "OrganizationId": guid("org", ORG_URL)}

    @app.get(f"{API}/incidents")
    def list_incidents(request: Request):
        claims = gate(request, "incident.read")
        if isinstance(claims, JSONResponse):
            return claims
        q = request.query_params
        if q.get("$orderby", "modifiedon asc") != "modifiedon asc":
            return dv_error(400, "0x80060888", "Simulator supports only $orderby=modifiedon asc")
        rows = []
        for r in incidents:
            ok = matches(r, q.get("$filter"))
            if isinstance(ok, JSONResponse):
                return ok
            if ok:
                rows.append(r)
        prefer = request.headers.get("prefer", "")
        m = re.search(r"odata\.maxpagesize=(\d+)", prefer)
        size = min(int(m.group(1)), 5000) if m else 5000
        start = int(q.get("$skiptoken", "0"))
        page = rows[start:start + size]
        value = []
        for r in page:
            sel = select(r, q.get("$select"), INCIDENT_COLUMNS, "incident", claims["roles"])
            if isinstance(sel, JSONResponse):
                return sel
            value.append(sel)
        out = {"@odata.context": f"{ORG_URL}{API}/$metadata#incidents", "value": value}
        if start + size < len(rows):
            params = {k: v for k, v in q.items() if k != "$skiptoken"}
            params["$skiptoken"] = str(start + size)
            out["@odata.nextLink"] = str(request.url.replace_query_params(**params))
        return out

    @app.get(API + "/incidents({incident_id})")
    def get_incident(incident_id: str, request: Request):
        claims = gate(request, "incident.read")
        if isinstance(claims, JSONResponse):
            return claims
        row = next((r for r in incidents if r["incidentid"] == incident_id), None)
        if row is None:
            return dv_error(404, "0x80040217", f"incident With Id = {incident_id} Does Not Exist")
        return select(row, request.query_params.get("$select"), INCIDENT_COLUMNS, "incident", claims["roles"])

    @app.get(API + "/contacts({contact_id})")
    def get_contact(contact_id: str, request: Request):
        claims = gate(request, "contact.read")
        if isinstance(claims, JSONResponse):
            return claims
        row = contacts.get(contact_id)
        if row is None:
            return dv_error(404, "0x80040217", f"contact With Id = {contact_id} Does Not Exist")
        return select(row, request.query_params.get("$select"), CONTACT_COLUMNS, "contact", claims["roles"])

    @app.api_route(API + "/{rest:path}", methods=["POST", "PATCH", "PUT", "DELETE"])
    def write_anything(rest: str, request: Request):
        claims = gate(request, "incident.write")
        if isinstance(claims, JSONResponse):
            return claims
        return dv_error(501, "0x0", "Writes are not simulated in phase 2")

    return app


def main() -> None:
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=int(os.environ.get("SIM_PORT", "8830")))


if __name__ == "__main__":
    main()
