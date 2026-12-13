"""Read-only Dataverse client: app token from Entra ID, paging, retries and an audit log.

Secrets come from the environment only (DATAVERSE_CLIENT_SECRET) and are never logged or put in errors.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

RETRY_STATUSES = {429, 502, 503, 504}


class DataverseError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"Dataverse {status} {code}: {message}")
        self.status, self.code = status, code


@dataclass
class Settings:
    tenant: str
    client_id: str
    client_secret: str
    org_url: str
    authority: str = "https://login.microsoftonline.com"

    @classmethod
    def from_env(cls) -> Settings:
        missing = [k for k in ("DATAVERSE_TENANT", "DATAVERSE_CLIENT_ID", "DATAVERSE_CLIENT_SECRET", "DATAVERSE_URL")
                   if not os.environ.get(k)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)} (see .env.example)")
        return cls(os.environ["DATAVERSE_TENANT"], os.environ["DATAVERSE_CLIENT_ID"], os.environ["DATAVERSE_CLIENT_SECRET"],
                   os.environ["DATAVERSE_URL"], os.environ.get("ENTRA_AUTHORITY", "https://login.microsoftonline.com"))

    def __repr__(self) -> str:  # never print the secret
        return f"Settings(tenant={self.tenant!r}, client_id={self.client_id!r}, client_secret='***', org_url={self.org_url!r})"


class AuditLog:
    """Append-only JSON lines: who called what, how many records, status. No record contents, no secrets."""

    def __init__(self, path: Path | None):
        self.path = path
        self.entries: list[dict] = []

    def write(self, **entry) -> None:
        entry = {"at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), **entry}
        self.entries.append(entry)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


class DataverseClient:
    def __init__(self, settings: Settings, http: httpx.Client, *, base_url: str | None = None,
                 audit: AuditLog | None = None, max_retries: int = 4, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        self.s = settings
        self.http = http
        self.base = (base_url or settings.org_url).rstrip("/") + "/api/data/v9.2"
        self.token_url = f"{settings.authority.rstrip('/')}/{settings.tenant}/oauth2/v2.0/token"
        self.audit = audit or AuditLog(None)
        self.max_retries = max_retries
        self.sleep = sleep
        self.clock = clock
        self._token: str | None = None
        self._token_exp = 0.0
        self.waited: list[float] = []

    # ---------- token ----------
    def _get_token(self, force: bool = False) -> str:
        if not force and self._token and self.clock() < self._token_exp - 300:  # refresh 5 min early
            return self._token
        r = self.http.post(self.token_url, data={
            "grant_type": "client_credentials", "client_id": self.s.client_id,
            "client_secret": self.s.client_secret, "scope": f"{self.s.org_url}/.default"})
        self.audit.write(actor=self.s.client_id, action="token", status=r.status_code)
        if r.status_code != 200:
            err = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            raise DataverseError(r.status_code, err.get("error", "token_error"), "could not get an app token")
        body = r.json()
        self._token, self._token_exp = body["access_token"], self.clock() + int(body["expires_in"])
        return self._token

    # ---------- requests ----------
    def _get(self, url: str, params: dict | None = None, headers: dict | None = None) -> dict:
        refreshed = False
        attempt = 0
        while True:
            hdrs = {"Authorization": f"Bearer {self._get_token()}", "Accept": "application/json",
                    "OData-MaxVersion": "4.0", "OData-Version": "4.0", **(headers or {})}
            started = time.perf_counter()
            r = self.http.get(url, params=params, headers=hdrs)
            body = r.json() if r.status_code == 200 else None
            self.audit.write(actor=self.s.client_id, action="GET", path=httpx.URL(url).path, status=r.status_code,
                             attempt=attempt + 1, ms=round((time.perf_counter() - started) * 1000, 1),
                             records=len(body["value"]) if body and "value" in body else None)
            if body is not None:
                return body
            if r.status_code == 401 and not refreshed:  # token expired or revoked: get a new one once
                refreshed = True
                self._get_token(force=True)
                continue
            if r.status_code in RETRY_STATUSES and attempt < self.max_retries:
                wait = float(r.headers.get("Retry-After", 2 ** attempt))
                self.waited.append(wait)
                self.sleep(wait)
                attempt += 1
                continue
            err = r.json().get("error", {}) if r.headers.get("content-type", "").startswith("application/json") else {}
            raise DataverseError(r.status_code, err.get("code", "?"), err.get("message", r.text[:200]))

    def whoami(self) -> dict:
        return self._get(f"{self.base}/WhoAmI")

    def iter_incidents(self, columns: list[str], modified_after: str | None = None, page_size: int = 50,
                       queue: str = "orders-support", inclusive: bool = False) -> Iterator[dict]:
        """All incidents of one queue, oldest change first, following @odata.nextLink.
        inclusive=True uses `ge` on the watermark (the sync dedupes, so nothing on the same second is missed)."""
        flt = f"ksa_queue eq '{queue}'"
        if modified_after:
            flt += f" and modifiedon {'ge' if inclusive else 'gt'} {modified_after}"
        url: str | None = f"{self.base}/incidents"
        params: dict | None = {"$select": ",".join(columns), "$filter": flt, "$orderby": "modifiedon asc"}
        while url:
            page = self._get(url, params=params, headers={
                "Prefer": f'odata.maxpagesize={page_size},odata.include-annotations="OData.Community.Display.V1.FormattedValue"'})
            yield from page["value"]
            url, params = page.get("@odata.nextLink"), None

    def get_contact(self, contact_id: str, columns: list[str]) -> dict:
        return self._get(f"{self.base}/contacts({contact_id})", params={"$select": ",".join(columns)})

    def case_children(self, entity_set: str, incident_id: str, columns: list[str]) -> list[dict]:
        """Rows of a child table (ksa_casemessages / ksa_statuschanges) for one case, oldest first."""
        page = self._get(f"{self.base}/{entity_set}",
                         params={"$select": ",".join(columns), "$filter": f"_ksa_case_value eq {incident_id}"})
        return page["value"]
