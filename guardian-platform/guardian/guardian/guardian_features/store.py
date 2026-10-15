"""Small SQLite store for the feature add-ons.

Privacy rules (same as the Guardian core):
  * No site names or phone numbers for allowed activity are ever written here.
    Habit baselines are hourly *counts per category*, nothing more.
  * Safe words are stored as scrypt hashes only.
  * Caller numbers, when needed, arrive already hashed from the add-on layer.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS habit_counts (
    device TEXT NOT NULL, kind TEXT NOT NULL, hour_ts INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (device, kind, hour_ts));
CREATE TABLE IF NOT EXISTS habit_baseline (
    device TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
    PRIMARY KEY (device, kind));
CREATE TABLE IF NOT EXISTS device_meta (
    device TEXT PRIMARY KEY, label TEXT, first_seen INTEGER, last_seen INTEGER, region TEXT);
CREATE TABLE IF NOT EXISTS anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, ts INTEGER, score INTEGER,
    kind TEXT, reasons TEXT, explained TEXT);
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, ts INTEGER, feature TEXT,
    score INTEGER, level TEXT, category TEXT, region TEXT);
CREATE TABLE IF NOT EXISTS scan_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, device TEXT, feature TEXT,
    payload TEXT, rule_score INTEGER, status TEXT DEFAULT 'pending', result TEXT);
CREATE TABLE IF NOT EXISTS safewords (
    household TEXT PRIMARY KEY, salt BLOB, hash BLOB, set_ts INTEGER);
CREATE TABLE IF NOT EXISTS safeword_attempts (
    household TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS recovery (
    device TEXT, playbook TEXT, done TEXT, started INTEGER, PRIMARY KEY (device, playbook));
CREATE TABLE IF NOT EXISTS breach_watch (
    email TEXT PRIMARY KEY, device TEXT, known TEXT DEFAULT '[]', last_check INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS recent_events (
    device TEXT, kind TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS alert_dedupe (
    device TEXT, reason TEXT, ts INTEGER, PRIMARY KEY (device, reason));
CREATE TABLE IF NOT EXISTS briefs (
    region TEXT, week TEXT, body TEXT, PRIMARY KEY (region, week));
"""


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.execute("PRAGMA journal_mode=WAL") if path != ":memory:" else None

    def ensure(self, schema: str) -> None:
        """A feature module brings its own CREATE TABLE IF NOT EXISTS statements (run once at mount)."""
        with self._lock:
            self._db.executescript(schema)

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur.lastrowid

    # --- helpers used by several modules -------------------------------------------------
    def touch_device(self, device: str, region: str | None = None, label: str | None = None):
        now = int(time.time())
        self.x("""INSERT INTO device_meta(device,label,first_seen,last_seen,region) VALUES(?,?,?,?,?)
                  ON CONFLICT(device) DO UPDATE SET last_seen=excluded.last_seen,
                  region=COALESCE(excluded.region, device_meta.region),
                  label=COALESCE(excluded.label, device_meta.label)""",
               (device, label, now, now, region))

    def device_region(self, device: str) -> str | None:
        r = self.q("SELECT region FROM device_meta WHERE device=?", (device,))
        return r[0]["region"] if r else None

    def log_check(self, device: str, feature: str, verdict: dict):
        self.x("INSERT INTO checks(device,ts,feature,score,level,category,region) VALUES(?,?,?,?,?,?,?)",
               (device, int(time.time()), feature, verdict.get("score", 0), verdict.get("level"),
                verdict.get("category"), self.device_region(device)))

    @staticmethod
    def dumps(o) -> str:
        return json.dumps(o, separators=(",", ":"))
