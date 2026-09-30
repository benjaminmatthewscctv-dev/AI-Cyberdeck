"""Caller reputation: the phone-number counterpart of the site verdict cache.

Every phone reports the numbers it flags (with the person's consent, and only
the number plus a category, never audio or transcript). Reports pool across
all users, so "this number just hit three of our users this morning" becomes a
pre-call warning for the fourth. Numbers are stored hashed so a leaked DB is
not a directory of who called whom.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time

CATEGORIES = ("scam", "spam", "robocall", "safe", "unknown")
DECAY_DAYS = 30


def normalize(number: str) -> str:
    """E.164-ish: digits only, assume US if 10 digits."""
    digits = re.sub(r"\D", "", number or "")
    if len(digits) == 10:
        digits = "1" + digits
    return "+" + digits if digits else ""


def number_hash(number: str, salt: str) -> str:
    return hashlib.sha256((salt + normalize(number)).encode()).hexdigest()


class CallerStore:
    def __init__(self, conn: sqlite3.Connection, salt: str):
        self.conn = conn
        self.salt = salt
        self.intel = None          # guardian_addons.intel.IntelStore, set when threat intel is mounted
        conn.execute("""CREATE TABLE IF NOT EXISTS caller_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nhash TEXT NOT NULL,
            device_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            score INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_caller_nhash ON caller_reports(nhash, created_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS caller_overrides (
            nhash TEXT PRIMARY KEY, category TEXT NOT NULL, note TEXT, created_at INTEGER NOT NULL)""")
        conn.commit()

    def report(self, number: str, device_id: int, category: str, score: int = 0) -> None:
        if category not in CATEGORIES:
            raise ValueError("bad category")
        nh = number_hash(number, self.salt)
        now = int(time.time())
        # one report per device per number per day
        self.conn.execute("DELETE FROM caller_reports WHERE nhash=? AND device_id=? AND created_at>?",
                          (nh, device_id, now - 86400))
        self.conn.execute("INSERT INTO caller_reports (nhash, device_id, category, score, created_at) VALUES (?,?,?,?,?)",
                          (nh, device_id, category, int(score), now))
        self.conn.commit()

    def set_override(self, number: str, category: str, note: str | None = None) -> None:
        if category not in CATEGORIES:
            raise ValueError("bad category")
        self.conn.execute("INSERT OR REPLACE INTO caller_overrides (nhash, category, note, created_at) VALUES (?,?,?,?)",
                          (number_hash(number, self.salt), category, note, int(time.time())))
        self.conn.commit()

    def lookup(self, number: str) -> dict:
        nh = number_hash(number, self.salt)
        ov = self.conn.execute("SELECT category, note FROM caller_overrides WHERE nhash=?", (nh,)).fetchone()
        if ov:
            return {"category": ov[0], "confidence": 100, "reports": 0, "reason": ov[1] or "Marked by administrator"}
        since = int(time.time()) - DECAY_DAYS * 86400
        rows = self.conn.execute(
            "SELECT category, score, created_at FROM caller_reports WHERE nhash=? AND created_at>?",
            (nh, since)).fetchall()
        if not rows:
            gov = self.intel.lookup_hash(nh) if self.intel is not None else None
            return gov or {"category": "unknown", "confidence": 0, "reports": 0, "reason": "No reports"}
        tally: dict[str, float] = {}
        now = time.time()
        for cat, score, ts in rows:
            age_days = (now - ts) / 86400
            w = max(0.2, 1 - age_days / DECAY_DAYS)      # recent reports count more
            tally[cat] = tally.get(cat, 0) + w * (1 + score / 100)
        cat = max(tally, key=tally.get)
        distinct = len({r for r in rows})
        confidence = min(100, int(40 + 20 * len(rows) + tally[cat] * 5))
        reason = f"{len(rows)} report{'s' if len(rows) != 1 else ''} in the last {DECAY_DAYS} days"
        return {"category": cat, "confidence": confidence, "reports": len(rows), "reason": reason,
                "distinct": distinct}

    def hot_numbers(self, hours: int = 24, min_reports: int = 3) -> list[dict]:
        since = int(time.time()) - hours * 3600
        rows = self.conn.execute(
            "SELECT nhash, COUNT(*) c FROM caller_reports WHERE created_at>? AND category IN ('scam','spam','robocall') "
            "GROUP BY nhash HAVING c>=? ORDER BY c DESC LIMIT 200", (since, min_reports)).fetchall()
        return [{"nhash": r[0], "reports": r[1]} for r in rows]
