"""Device tokens for the browser extension and the phone app.

The dashboard uses a signed session cookie; extensions and phones can't share
that, so each gets a long random bearer token minted from the dashboard.
Tokens are stored hashed. Revoking a device revokes its token.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    kind: str          # "extension" | "phone" | "agent"
    created_at: int
    last_seen: int | None


class TokenStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.execute("""CREATE TABLE IF NOT EXISTS api_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL,
            last_seen INTEGER,
            revoked INTEGER NOT NULL DEFAULT 0)""")
        self.conn.commit()

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def mint(self, name: str, kind: str) -> tuple[Device, str]:
        if kind not in ("extension", "phone", "agent"):
            raise ValueError("kind must be extension, phone or agent")
        name = name.strip()[:60] or kind.title()
        token = "gd_" + secrets.token_urlsafe(32)
        now = int(time.time())
        cur = self.conn.execute(
            "INSERT INTO api_devices (name, kind, token_hash, created_at) VALUES (?,?,?,?)",
            (name, kind, self._hash(token), now))
        self.conn.commit()
        return Device(cur.lastrowid, name, kind, now, None), token

    def lookup(self, token: str | None) -> Device | None:
        if not token or not token.startswith("gd_"):
            return None
        row = self.conn.execute(
            "SELECT id, name, kind, created_at, last_seen FROM api_devices WHERE token_hash=? AND revoked=0",
            (self._hash(token),)).fetchone()
        if not row:
            return None
        self.conn.execute("UPDATE api_devices SET last_seen=? WHERE id=?", (int(time.time()), row[0]))
        self.conn.commit()
        return Device(*row)

    def revoke(self, device_id: int) -> bool:
        cur = self.conn.execute("UPDATE api_devices SET revoked=1 WHERE id=? AND revoked=0", (device_id,))
        self.conn.commit()
        return cur.rowcount == 1

    def list(self) -> list[Device]:
        rows = self.conn.execute(
            "SELECT id, name, kind, created_at, last_seen FROM api_devices WHERE revoked=0 ORDER BY id").fetchall()
        return [Device(*r) for r in rows]
