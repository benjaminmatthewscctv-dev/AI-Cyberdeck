"""Redundant nodes: the home PC and the deck hub show the same information, and either can serve a phone.

What replicates (on every peer sync, both directions, a few minutes apart):

    device tokens       api_devices by token hash: a phone linked on one node works on the other; a
                        revocation on either node revokes it everywhere (revocation is one-way)
    lists               custom block / allow and the corpus sets, last change wins per entry
                        (removals travel too, as timestamped tombstones)
    overrides           household-wide permanent allow / block decisions, last change wins per domain
    caller reports      the phones' number reports (hashed; both nodes must share CALLER_SALT)
    sessions            capture-session *shapes* (tags, sequence, score, timing). The sealed envelope
                        never travels: it stays on the node that received it and leaves only by SSH export.

Already shared by admin.py: deep / labelled verdicts, caller overrides, cluster indicators, app releases.
Node-local on purpose: DNS holds and blocks (they belong to the resolver a device uses), shadow rows,
the audit log, secrets.

Every replicated row carries an origin ("<node>:<id>") so a row never comes back to the node that wrote
it and repeated syncs never duplicate. GUARDIAN_NODE_NAME must differ between nodes.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

from . import attackshape
from .callers import CATEGORIES as CALLER_CATEGORIES

_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_SEQ = re.compile(r"^[A-Z>]{0,120}$")
KINDS = ("extension", "phone", "agent")
WINDOW = 30 * 86400
MAX_ROWS = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS repl_list (
    list TEXT NOT NULL, entry TEXT NOT NULL, present INTEGER NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (list, entry)
);
CREATE TABLE IF NOT EXISTS repl_override (
    domain TEXT PRIMARY KEY, action TEXT NOT NULL, present INTEGER NOT NULL, ts REAL NOT NULL
);
"""


def _add_column(conn: sqlite3.Connection, table: str, column: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if cols and column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


class Replicator:
    def __init__(self, conn: sqlite3.Connection, node: str, lists: dict[str, tuple[Path, str, Callable[[str], str | None]]],
                 read_list: Callable[[Path], list[str]], write_list: Callable[[Path, list[str], str], None]):
        """lists: name -> (file, header, cleaner)."""
        self.conn, self.node, self.lists = conn, node, lists
        self.read_list, self.write_list = read_list, write_list
        conn.executescript(SCHEMA)
        for table in ("caller_reports", "sessions"):
            _add_column(conn, table, "origin")
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_origin ON {table}(origin)")
            except sqlite3.OperationalError:
                pass
        conn.commit()

    # ------------------------------------------------------------ reconcile local state
    def reconcile(self) -> None:
        """Record local changes (made in the panel, by a label, or by hand in the files) with a timestamp,
        so last-change-wins can compare them with a peer's."""
        now = time.time()
        for name, (path, _hdr, _clean) in self.lists.items():
            current = set(self.read_list(path))
            state = {e: p for e, p in self.conn.execute("SELECT entry, present FROM repl_list WHERE list=?", (name,)).fetchall()}
            for e in current:
                if state.get(e) != 1:
                    self.conn.execute("INSERT INTO repl_list(list, entry, present, ts) VALUES (?,?,1,?) "
                                      "ON CONFLICT(list, entry) DO UPDATE SET present=1, ts=excluded.ts", (name, e, now))
            for e, p in state.items():
                if p == 1 and e not in current:
                    self.conn.execute("UPDATE repl_list SET present=0, ts=? WHERE list=? AND entry=?", (now, name, e))
        current = {}
        for domain, action in self.conn.execute(
                "SELECT domain, action FROM overrides WHERE device_id IS NULL AND expires_at IS NULL ORDER BY id").fetchall():
            current[domain] = action
        state = {d: (a, p) for d, a, p in self.conn.execute("SELECT domain, action, present FROM repl_override").fetchall()}
        for d, a in current.items():
            if state.get(d) != (a, 1):
                self.conn.execute("INSERT INTO repl_override(domain, action, present, ts) VALUES (?,?,1,?) "
                                  "ON CONFLICT(domain) DO UPDATE SET action=excluded.action, present=1, ts=excluded.ts", (d, a, now))
        for d, (a, p) in state.items():
            if p == 1 and d not in current:
                self.conn.execute("UPDATE repl_override SET present=0, ts=? WHERE domain=?", (now, d))
        self.conn.commit()

    # ------------------------------------------------------------ export
    def export(self) -> dict:
        self.reconcile()
        since = time.time() - WINDOW
        devices = [{"token_hash": r[0], "name": r[1], "kind": r[2], "created_at": r[3], "revoked": bool(r[4])}
                   for r in self.conn.execute("SELECT token_hash, name, kind, created_at, revoked FROM api_devices").fetchall()]
        reports = [{"origin": r[5] or f"{self.node}:{r[0]}", "nhash": r[1], "category": r[2], "score": r[3], "created_at": r[4],
                    "device": r[6]}
                   for r in self.conn.execute(
                       "SELECT r.id, r.nhash, r.category, r.score, r.created_at, r.origin, d.token_hash FROM caller_reports r "
                       "LEFT JOIN api_devices d ON d.id=r.device_id WHERE r.created_at>? ORDER BY r.created_at DESC LIMIT ?",
                       (since, MAX_ROWS)).fetchall()]
        sessions = [{"origin": r[12] or f"{self.node}:{r[0]}", "ts": r[1], "household": r[2], "device_kind": r[3], "kind": r[4],
                     "started_at": r[5], "ended_at": r[6], "tags": json.loads(r[7]), "sequence": r[8], "score": r[9],
                     "level": r[10], "expires_at": r[11]}
                    for r in self.conn.execute(
                        "SELECT id, ts, household, device_kind, kind, started_at, ended_at, tags, sequence, score, level, expires_at, origin "
                        "FROM sessions WHERE ts>? ORDER BY ts DESC LIMIT ?", (since, MAX_ROWS)).fetchall()]
        return {
            "replication": 1, "node": self.node,
            "lists": [{"list": r[0], "entry": r[1], "present": bool(r[2]), "ts": r[3]}
                      for r in self.conn.execute("SELECT list, entry, present, ts FROM repl_list").fetchall()],
            "overrides": [{"domain": r[0], "action": r[1], "present": bool(r[2]), "ts": r[3]}
                          for r in self.conn.execute("SELECT domain, action, present, ts FROM repl_override").fetchall()],
            "devices": devices, "caller_reports": reports, "sessions": sessions,
        }

    # ------------------------------------------------------------ import
    def import_(self, exp: dict, caller_salt_ok: bool) -> dict:
        res = {"lists": 0, "overrides": 0, "devices": 0, "revoked": 0, "caller_reports": 0, "sessions": 0, "skipped": []}
        if exp.get("replication") != 1:
            return res
        if exp.get("node") == self.node:
            res["skipped"].append("peer reports the same GUARDIAN_NODE_NAME as this node; nothing replicated")
            return res
        self.reconcile()
        mine = self.node + ":"

        # lists: last change wins per entry
        changed: set[str] = set()
        for row in (exp.get("lists") or [])[:MAX_ROWS * 4]:
            if not isinstance(row, dict) or row.get("list") not in self.lists:
                continue
            name = row["list"]
            entry = self.lists[name][2](str(row.get("entry", "")))
            try:
                ts = float(row.get("ts", 0))
            except (TypeError, ValueError):
                continue
            if not entry or ts > time.time() + 300:
                continue
            local = self.conn.execute("SELECT ts FROM repl_list WHERE list=? AND entry=?", (name, entry)).fetchone()
            if local and local[0] >= ts:
                continue
            self.conn.execute("INSERT INTO repl_list(list, entry, present, ts) VALUES (?,?,?,?) ON CONFLICT(list, entry) "
                              "DO UPDATE SET present=excluded.present, ts=excluded.ts", (name, entry, int(bool(row.get("present"))), ts))
            changed.add(name)
            res["lists"] += 1
        for name in changed:
            path, header, _ = self.lists[name]
            entries = [e for (e,) in self.conn.execute("SELECT entry FROM repl_list WHERE list=? AND present=1", (name,)).fetchall()]
            self.write_list(path, entries, header)
        res["lists_changed"] = sorted(changed)

        # household-wide permanent overrides: last change wins per domain
        for row in (exp.get("overrides") or [])[:MAX_ROWS]:
            if not isinstance(row, dict) or row.get("action") not in ("allow", "block"):
                continue
            domain = self.lists["block"][2](str(row.get("domain", "")))
            try:
                ts = float(row.get("ts", 0))
            except (TypeError, ValueError):
                continue
            if not domain or ts > time.time() + 300:
                continue
            local = self.conn.execute("SELECT ts FROM repl_override WHERE domain=?", (domain,)).fetchone()
            if local and local[0] >= ts:
                continue
            present = bool(row.get("present"))
            self.conn.execute("INSERT INTO repl_override(domain, action, present, ts) VALUES (?,?,?,?) ON CONFLICT(domain) "
                              "DO UPDATE SET action=excluded.action, present=excluded.present, ts=excluded.ts",
                              (domain, row["action"], int(present), ts))
            self.conn.execute("DELETE FROM overrides WHERE domain=? AND device_id IS NULL AND expires_at IS NULL", (domain,))
            if present:
                self.conn.execute("INSERT INTO overrides(device_id, domain, action, expires_at, created_at) VALUES (NULL,?,?,NULL,?)",
                                  (domain, row["action"], ts))
            res["overrides"] += 1

        # device tokens (hashes only): new ones are added, revocation is one-way
        for row in (exp.get("devices") or [])[:MAX_ROWS]:
            if not isinstance(row, dict):
                continue
            th, kind = str(row.get("token_hash", "")), row.get("kind")
            if not _HEX64.match(th) or kind not in KINDS:
                continue
            local = self.conn.execute("SELECT id, revoked FROM api_devices WHERE token_hash=?", (th,)).fetchone()
            if not local:
                try:
                    created = int(row.get("created_at") or time.time())
                except (TypeError, ValueError):
                    created = int(time.time())
                self.conn.execute("INSERT INTO api_devices(name, kind, token_hash, created_at, revoked) VALUES (?,?,?,?,?)",
                                  (str(row.get("name") or kind)[:60], kind, th, created, int(bool(row.get("revoked")))))
                res["devices"] += 1
            elif row.get("revoked") and not local[1]:
                self.conn.execute("UPDATE api_devices SET revoked=1 WHERE id=?", (local[0],))
                res["revoked"] += 1

        # caller reports (append-only, by origin)
        rows = exp.get("caller_reports") or []
        if rows and not caller_salt_ok:
            res["skipped"].append("caller reports: CALLER_SALT differs, hashes would not match")
            rows = []
        for row in rows[:MAX_ROWS]:
            if not isinstance(row, dict):
                continue
            origin = str(row.get("origin", ""))[:80]
            nh, cat = str(row.get("nhash", "")), row.get("category")
            if not origin or origin.startswith(mine) or not _HEX64.match(nh) or cat not in CALLER_CATEGORIES:
                continue
            if self.conn.execute("SELECT 1 FROM caller_reports WHERE origin=?", (origin,)).fetchone():
                continue
            try:
                score, created = max(0, min(100, int(row.get("score", 0)))), int(float(row.get("created_at")))
            except (TypeError, ValueError):
                continue
            dev = self.conn.execute("SELECT id FROM api_devices WHERE token_hash=?", (str(row.get("device") or ""),)).fetchone()
            self.conn.execute("INSERT INTO caller_reports(nhash, device_id, category, score, created_at, origin) VALUES (?,?,?,?,?,?)",
                              (nh, dev[0] if dev else -1, cat, score, created, origin))
            res["caller_reports"] += 1

        # session shapes (append-only, by origin). Envelopes never travel.
        for row in (exp.get("sessions") or [])[:MAX_ROWS]:
            if not isinstance(row, dict):
                continue
            origin = str(row.get("origin", ""))[:80]
            if not origin or origin.startswith(mine) or self.conn.execute("SELECT 1 FROM sessions WHERE origin=?", (origin,)).fetchone():
                continue
            try:
                ts, score, exp_at = float(row["ts"]), max(0, min(100, int(row["score"]))), float(row["expires_at"])
            except (KeyError, TypeError, ValueError):
                continue
            tags = sorted({t for t in (row.get("tags") or []) if isinstance(t, str) and t in attackshape.TAGS})
            seq = str(row.get("sequence") or "")
            kind = row.get("kind") if row.get("kind") in ("call", "desktop", "browser") else None
            if not kind or not _SEQ.match(seq):
                continue
            self.conn.execute(
                "INSERT INTO sessions(ts, household, device_kind, kind, started_at, ended_at, tags, sequence, score, level, envelope, "
                "envelope_fp, expires_at, origin) VALUES (?,?,?,?,?,?,?,?,?,?,NULL,NULL,?,?)",
                (ts, str(row.get("household") or "")[:64], str(row.get("device_kind") or "device")[:20], kind,
                 row.get("started_at"), row.get("ended_at"), json.dumps(tags), seq, score, attackshape._level(score), exp_at, origin))
            day = time.strftime("%Y-%m-%d", time.gmtime(ts))
            for t in tags:
                self.conn.execute("INSERT INTO pattern_daily(day, tag, kind, n) VALUES (?,?,?,1) "
                                  "ON CONFLICT(day, tag, kind) DO UPDATE SET n=n+1", (day, t, kind))
            if seq:
                self.conn.execute("INSERT INTO sequence_daily(day, sequence, n) VALUES (?,?,1) "
                                  "ON CONFLICT(day, sequence) DO UPDATE SET n=n+1", (day, seq))
            res["sessions"] += 1
        self.conn.commit()
        return res
