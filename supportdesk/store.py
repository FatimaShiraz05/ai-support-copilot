"""Local workspace store (SQLite) and the incremental, idempotent case sync from Dataverse.

Dataverse stays the source of truth. The store keeps only the fields the workspace shows,
with the source `modifiedon` and the time we synced, so the UI can tell fresh data from stale data.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .dataverse import DataverseClient, DataverseError
from .mapping import MappingError, from_dataverse, mapping

STALE_AFTER = timedelta(minutes=15)

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY, dataverse_id TEXT NOT NULL, title TEXT NOT NULL, description TEXT,
    status TEXT NOT NULL, priority TEXT NOT NULL, urgency TEXT NOT NULL, category TEXT NOT NULL, channel TEXT,
    queue TEXT, owner TEXT, customer_ref TEXT, customer_name TEXT, customer_email TEXT,
    order_id TEXT, order_value_myr REAL, created_on TEXT NOT NULL, source_modified_on TEXT NOT NULL,
    synced_at TEXT NOT NULL, content_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    case_id TEXT NOT NULL, seq INTEGER NOT NULL, author TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (case_id, seq)
);
CREATE TABLE IF NOT EXISTS status_history (
    case_id TEXT NOT NULL, seq INTEGER NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL,
    PRIMARY KEY (case_id, seq)
);
CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1), watermark TEXT, last_run_at TEXT, last_success_at TEXT,
    last_error TEXT
);
INSERT OR IGNORE INTO sync_state (id) VALUES (1);
CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT, ok INTEGER,
    read INTEGER, inserted INTEGER, updated INTEGER, unchanged INTEGER, error TEXT, actor TEXT
);
CREATE TABLE IF NOT EXISTS access_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, user TEXT NOT NULL, role TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT, allowed INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS access_audit_no_update BEFORE UPDATE ON access_audit
BEGIN SELECT RAISE(ABORT, 'access_audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS access_audit_no_delete BEFORE DELETE ON access_audit
BEGIN SELECT RAISE(ABORT, 'access_audit is append-only'); END;
"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()  # one connection, shared by the API and the sync thread

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    # ---------- reads ----------
    def sync_state(self) -> dict:
        return self._all("SELECT * FROM sync_state WHERE id = 1")[0]

    def cases(self) -> list[dict]:
        return self._all("SELECT * FROM cases ORDER BY created_on DESC")

    def case(self, case_id: str) -> dict | None:
        with self.lock:
            rows = self._all("SELECT * FROM cases WHERE case_id = ?", (case_id,))
            if not rows:
                return None
            out = rows[0]
            out["messages"] = self._all("SELECT author, text, at FROM messages WHERE case_id = ? ORDER BY seq", (case_id,))
            out["status_history"] = self._all(
                "SELECT status, at FROM status_history WHERE case_id = ? ORDER BY seq", (case_id,))
            return out

    def timelines(self) -> dict[str, dict]:
        """case_id -> {messages, status_history} for every case (one query each)."""
        out: dict[str, dict] = {}
        with self.lock:
            msgs = self._all("SELECT case_id, author, text, at FROM messages ORDER BY case_id, seq")
            hist = self._all("SELECT case_id, status, at FROM status_history ORDER BY case_id, seq")
        for r in msgs:
            out.setdefault(r.pop("case_id"), {"messages": [], "status_history": []})["messages"].append(r)
        for r in hist:
            out.setdefault(r.pop("case_id"), {"messages": [], "status_history": []})["status_history"].append(r)
        return out

    def runs(self, limit: int = 10) -> list[dict]:
        return self._all("SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,))

    # ---------- audit (append-only, enforced by triggers) ----------
    def audit(self, user: str, role: str, action: str, target: str | None, allowed: bool, at: datetime | None = None):
        with self.lock:
            self.db.execute("INSERT INTO access_audit (at, user, role, action, target, allowed) VALUES (?,?,?,?,?,?)",
                            (iso(at or utc_now()), user, role, action, target, int(allowed)))

    def audit_rows(self, limit: int = 200) -> list[dict]:
        return self._all("SELECT * FROM access_audit ORDER BY id DESC LIMIT ?", (limit,))


def freshness(state: dict, now: datetime) -> dict:
    """fresh / stale / never, plus whether the last run failed."""
    last = state.get("last_success_at")
    if not last:
        label = "never"
        age = None
    else:
        age = (now - datetime.fromisoformat(last)).total_seconds() / 60
        label = "fresh" if age <= STALE_AFTER.total_seconds() / 60 else "stale"
    return {"state": label, "minutes_since_success": round(age, 1) if age is not None else None,
            "last_success_at": last, "last_run_at": state.get("last_run_at"),
            "last_error": state.get("last_error"), "watermark": state.get("watermark")}


@dataclass
class SyncResult:
    ok: bool
    read: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    watermark: str | None = None
    error: str | None = None
    changed_ids: list[str] = field(default_factory=list)


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def sync_cases(client: DataverseClient, store: Store, now: Callable[[], datetime] = utc_now,
               actor: str = "scheduler", page_size: int = 50) -> SyncResult:
    """Incremental sync. Reads records changed at or after the watermark (>=, so nothing on the same second is missed),
    skips records whose content has not changed (idempotent), and applies everything in ONE transaction:
    if any call fails, nothing is written and the watermark stays where it was."""
    with store.lock:
        return _sync_locked(client, store, now, actor, page_size)


def _sync_locked(client: DataverseClient, store: Store, now: Callable[[], datetime], actor: str,
                 page_size: int) -> SyncResult:
    started = now()
    state = store.sync_state()
    wm = state["watermark"]
    res = SyncResult(ok=False, watermark=wm)
    db = store.db
    db.execute("BEGIN IMMEDIATE")
    try:
        new_wm = wm
        known = {r["case_id"]: (r["content_hash"], r["customer_ref"], r["customer_name"], r["customer_email"])
                 for r in db.execute("SELECT case_id, content_hash, customer_ref, customer_name, customer_email FROM cases")}
        for rec in client.iter_incidents(mapping()["read_columns"], modified_after=wm, page_size=page_size,
                                         inclusive=True):
            res.read += 1
            case = from_dataverse(rec)
            msgs = client.case_children("ksa_casemessages", case["dataverse_id"], ["ksa_author", "ksa_text", "createdon"])
            hist = client.case_children("ksa_statuschanges", case["dataverse_id"], ["ksa_status", "createdon"])
            content = {**case, "messages": msgs, "status_history": hist}
            content.pop("modified_on")
            h = _hash(content)
            prev = known.get(case["case_id"])
            new_wm = max(new_wm or "", case["modified_on"])
            if prev and prev[0] == h:
                res.unchanged += 1
                continue
            if prev and prev[1] == case["customer_ref"] and prev[2]:
                name, email = prev[2], prev[3]
            else:  # only ask for the contact when it is new or changed (fewer calls, least data)
                contact = client.get_contact(case["customer_ref"], ["fullname", "emailaddress1"])
                name, email = contact.get("fullname"), contact.get("emailaddress1")
            db.execute("DELETE FROM messages WHERE case_id = ?", (case["case_id"],))
            db.execute("DELETE FROM status_history WHERE case_id = ?", (case["case_id"],))
            db.execute("""INSERT INTO cases VALUES (:case_id,:dataverse_id,:title,:description,:status,:priority,:urgency,
                :category,:channel,:queue,:owner,:customer_ref,:name,:email,:order_id,:order_value_myr,:created_on,
                :modified_on,:synced_at,:hash)
                ON CONFLICT(case_id) DO UPDATE SET dataverse_id=excluded.dataverse_id, title=excluded.title,
                description=excluded.description, status=excluded.status, priority=excluded.priority,
                urgency=excluded.urgency, category=excluded.category, channel=excluded.channel, queue=excluded.queue,
                owner=excluded.owner, customer_ref=excluded.customer_ref, customer_name=excluded.customer_name,
                customer_email=excluded.customer_email, order_id=excluded.order_id,
                order_value_myr=excluded.order_value_myr, created_on=excluded.created_on,
                source_modified_on=excluded.source_modified_on, synced_at=excluded.synced_at,
                content_hash=excluded.content_hash""",
                       {**case, "name": name, "email": email, "synced_at": iso(started), "hash": h})
            db.executemany("INSERT INTO messages VALUES (?,?,?,?,?)",
                           [(case["case_id"], n, m["ksa_author"], m["ksa_text"], m["createdon"]) for n, m in enumerate(msgs)])
            db.executemany("INSERT INTO status_history VALUES (?,?,?,?)",
                           [(case["case_id"], n, s["ksa_status"], s["createdon"]) for n, s in enumerate(hist)])
            if prev:
                res.updated += 1
            else:
                res.inserted += 1
            known[case["case_id"]] = (h, case["customer_ref"], name, email)
            res.changed_ids.append(case["case_id"])
        db.execute("UPDATE sync_state SET watermark = ?, last_run_at = ?, last_success_at = ?, last_error = NULL WHERE id = 1",
                   (new_wm, iso(started), iso(now())))
        db.execute("COMMIT")
        res.ok, res.watermark = True, new_wm
    except (DataverseError, MappingError, httpx.HTTPError, KeyError) as e:
        db.execute("ROLLBACK")
        res.inserted = res.updated = res.unchanged = 0  # nothing was applied
        res.changed_ids = []
        res.error = f"{type(e).__name__}: {e}"
        db.execute("UPDATE sync_state SET last_run_at = ?, last_error = ? WHERE id = 1", (iso(started), res.error))
    db.execute("INSERT INTO sync_runs (started_at, finished_at, ok, read, inserted, updated, unchanged, error, actor) "
               "VALUES (?,?,?,?,?,?,?,?,?)", (iso(started), iso(now()), int(res.ok), res.read, res.inserted,
                                               res.updated, res.unchanged, res.error, actor))
    return res
