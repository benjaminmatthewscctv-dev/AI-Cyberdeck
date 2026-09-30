"""SQLite storage. Allowed lookups are never logged; only blocks and holds are."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    ip TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,                 -- wireguard | lan
    mode TEXT NOT NULL DEFAULT 'standard',
    tunnel TEXT,                        -- dns_only | lan | full (wireguard only)
    wg_public_key TEXT,
    wg_psk TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS verdicts (
    host TEXT PRIMARY KEY,
    score INTEGER NOT NULL,
    category TEXT,
    reasons TEXT NOT NULL,
    source TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    device_id INTEGER,
    device_name TEXT NOT NULL,
    host TEXT NOT NULL,
    registered_domain TEXT NOT NULL,
    category TEXT,
    score INTEGER NOT NULL,
    reasons TEXT NOT NULL,
    status TEXT NOT NULL,               -- blocked | pending | approved | denied
    decided_at REAL
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS events_lookup ON events(device_id, registered_domain, status);

CREATE TABLE IF NOT EXISTS overrides (
    id INTEGER PRIMARY KEY,
    device_id INTEGER,                  -- NULL means every device
    domain TEXT NOT NULL,
    action TEXT NOT NULL,               -- allow | block
    expires_at REAL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS overrides_domain ON overrides(domain);

CREATE TABLE IF NOT EXISTS daily_stats (
    day TEXT PRIMARY KEY,
    queries INTEGER NOT NULL DEFAULT 0,
    stopped INTEGER NOT NULL DEFAULT 0
);
"""


def today() -> str:
    return time.strftime("%Y-%m-%d")


class DB:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            if str(path) != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(SCHEMA)

    # -- primitives -----------------------------------------------------
    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def row(self, sql: str, args: tuple = ()) -> dict | None:
        found = self.rows(sql, args)
        return found[0] if found else None

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.conn.execute(sql, args).lastrowid

    # -- key/value ------------------------------------------------------
    def kv_get(self, key: str) -> str | None:
        r = self.row("SELECT v FROM kv WHERE k=?", (key,))
        return r["v"] if r else None

    def kv_set(self, key: str, value: str) -> None:
        self.run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    # -- verdict cache --------------------------------------------------
    def verdict_get(self, host: str) -> dict | None:
        r = self.row("SELECT * FROM verdicts WHERE host=? AND expires_at>?", (host, time.time()))
        if r:
            r["reasons"] = json.loads(r["reasons"])
        return r

    def verdict_put(self, host: str, score: int, category: str | None, reasons: list[str],
                    source: str, ttl: float) -> None:
        self.run(
            "INSERT INTO verdicts(host,score,category,reasons,source,expires_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET score=excluded.score, category=excluded.category, "
            "reasons=excluded.reasons, source=excluded.source, expires_at=excluded.expires_at",
            (host, score, category, json.dumps(reasons), source, time.time() + ttl),
        )

    def verdict_purge_expired(self) -> None:
        self.run("DELETE FROM verdicts WHERE expires_at<=?", (time.time(),))

    # -- overrides ------------------------------------------------------
    def override_for(self, candidates: list[str], device_id: int | None) -> str | None:
        if not candidates:
            return None
        marks = ",".join("?" for _ in candidates)
        r = self.row(
            f"SELECT action FROM overrides WHERE domain IN ({marks}) "
            "AND (device_id IS NULL OR device_id IS ?) "
            "AND (expires_at IS NULL OR expires_at>?) "
            "ORDER BY (device_id IS NULL), length(domain) DESC, id DESC LIMIT 1",
            (*candidates, device_id, time.time()),
        )
        return r["action"] if r else None

    def add_override(self, domain: str, action: str, device_id: int | None, ttl: float | None) -> int:
        expires = time.time() + ttl if ttl else None
        return self.run(
            "INSERT INTO overrides(device_id,domain,action,expires_at,created_at) VALUES(?,?,?,?,?)",
            (device_id, domain, action, expires, time.time()),
        )

    def list_overrides(self) -> list[dict]:
        return self.rows(
            "SELECT o.*, d.name AS device_name FROM overrides o LEFT JOIN devices d ON d.id=o.device_id "
            "WHERE o.expires_at IS NULL OR o.expires_at>? ORDER BY o.id DESC", (time.time(),))

    def delete_override(self, override_id: int) -> None:
        self.run("DELETE FROM overrides WHERE id=?", (override_id,))

    # -- events ---------------------------------------------------------
    def recent_event(self, device_id: int | None, registered: str, status: str, within_s: float) -> dict | None:
        return self.row(
            "SELECT * FROM events WHERE device_id IS ? AND registered_domain=? AND status=? AND ts>? "
            "ORDER BY id DESC LIMIT 1",
            (device_id, registered, status, time.time() - within_s),
        )

    def add_event(self, device_id, device_name, host, registered, category, score, reasons, status) -> int:
        return self.run(
            "INSERT INTO events(ts,device_id,device_name,host,registered_domain,category,score,reasons,status) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), device_id, device_name, host, registered, category, score, json.dumps(reasons), status),
        )

    def get_event(self, event_id: int) -> dict | None:
        r = self.row("SELECT * FROM events WHERE id=?", (event_id,))
        if r:
            r["reasons"] = json.loads(r["reasons"])
        return r

    def list_events(self, status: str | None = None, limit: int = 50) -> list[dict]:
        if status:
            found = self.rows("SELECT * FROM events WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
        else:
            found = self.rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        for r in found:
            r["reasons"] = json.loads(r["reasons"])
        return found

    def decide_event(self, event_id: int, status: str) -> None:
        self.run("UPDATE events SET status=?, decided_at=? WHERE id=?", (status, time.time(), event_id))

    # -- devices --------------------------------------------------------
    def list_devices(self) -> list[dict]:
        return self.rows(
            "SELECT id,name,ip,kind,mode,tunnel,created_at FROM devices ORDER BY created_at")

    def get_device(self, device_id: int) -> dict | None:
        return self.row("SELECT * FROM devices WHERE id=?", (device_id,))

    def add_device(self, name, ip, kind, mode, tunnel=None, pub=None, psk=None) -> int:
        return self.run(
            "INSERT INTO devices(name,ip,kind,mode,tunnel,wg_public_key,wg_psk,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (name, ip, kind, mode, tunnel, pub, psk, time.time()),
        )

    def update_device(self, device_id: int, **fields) -> None:
        allowed = {k: v for k, v in fields.items() if k in ("name", "mode")}
        if not allowed:
            return
        sets = ",".join(f"{k}=?" for k in allowed)
        self.run(f"UPDATE devices SET {sets} WHERE id=?", (*allowed.values(), device_id))

    def delete_device(self, device_id: int) -> None:
        self.run("DELETE FROM overrides WHERE device_id=?", (device_id,))
        self.run("DELETE FROM devices WHERE id=?", (device_id,))

    def wireguard_peers(self) -> list[dict]:
        return self.rows("SELECT * FROM devices WHERE kind='wireguard'")

    # -- stats ----------------------------------------------------------
    def add_stats(self, queries: int, stopped: int) -> None:
        if not queries and not stopped:
            return
        self.run(
            "INSERT INTO daily_stats(day,queries,stopped) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET "
            "queries=queries+excluded.queries, stopped=stopped+excluded.stopped",
            (today(), queries, stopped),
        )

    def stats(self, days: int = 7) -> list[dict]:
        return self.rows("SELECT * FROM daily_stats ORDER BY day DESC LIMIT ?", (days,))
