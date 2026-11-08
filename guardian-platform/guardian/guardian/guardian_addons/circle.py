"""Trusted circle: the people who verify for the protected person, and the numbers the phone's dashboard shows.

Roles (per linked phone):

    owner       the protected person's own phone. The default for every linked phone.
    verifier    a second person (a son, a daughter, a neighbour) who joined with an invite. A verifier answers
                "is this safe?" requests and decides held sites. The owner cannot decide their own holds:
                the point of a hold is that someone else looks first.
    caregiver   a paid or informal helper (#23). May read alerts, held sites, documents, payees and computers so
                they can help in the moment, but may NOT decide a hold, add or remove a payee, change a member's
                type or add an authorised person. Every caregiver action is written to caregiver_log and shown to
                the verifiers (GET /api/circle/caregiver_log). The feature layer enforces the same bar with
                guardian_features.people.caregiver_guard.

How a verifier or caregiver joins: the owner's phone (or the admin panel) mints an invite code, single-use, valid
for a day, carrying the role. The second phone sends the code to POST /api/circle/join and receives its own device
token. Only the hash of the code is stored.

What is stored about a request: who asked (device name), the kind, a short summary with numbers, names and
codes redacted, a risk score, and the answer. Never a phone number, never audio, never a transcript.

Roles and requests replicate between nodes (see export / import_); invites and site holds stay on the node
that made them.

Endpoints (device bearer token unless noted):
    GET    /api/circle                          me, members, requests, holds
    GET    /api/circle/dashboard                counts for the phone's home screen
    POST   /api/circle/invite   {name, role?: verifier|caregiver}   owner only -> {code, expires_at, role}
    POST   /api/circle/join     {code, name}    no token: the code is the credential -> {token, role}
    DELETE /api/circle/members/{device_id}      owner only
    POST   /api/circle/ask      {kind, summary, score}
    POST   /api/circle/requests/{id}/answer     {verdict: safe|scam, note}     anyone in the circle but the asker
    POST   /api/circle/holds/{event_id}         {decision: approve|deny}       verifier only (never a caregiver)
    GET    /api/circle/caregiver_log            owner and verifiers: what the caregiver read or tried to change
Admin panel (dashboard session): GET /api/admin/circle, POST /api/admin/circle/invite,
    POST /api/admin/circle/members/{device_id}/role, DELETE /api/admin/circle/members/{device_id},
    GET /api/admin/circle/caregiver_log
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import secrets
import sqlite3
import time
import urllib.parse
import uuid
from collections import defaultdict, deque
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import attackshape
from .redact import redact
from .tokens import Device, TokenStore

ROLES = ("owner", "verifier", "caregiver")
INVITE_ROLES = ("owner", "verifier", "caregiver")
CAREGIVER_BARRED = ("decide_hold", "add_payee", "remove_payee", "set_member_type", "add_authorised", "remove_authorised")
CAREGIVER_REFUSED = "A caregiver can see this but not change it. Ask one of the family's verifiers to do it."
CAREGIVER_LOG_DAYS = 90
KINDS = ("call", "site", "message", "other")
VERDICTS = ("safe", "scam")
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"        # no 0/O/1/I/L: the code may be read aloud
INVITE_TTL = 24 * 3600
REQUEST_TTL = 24 * 3600
MAX_MEMBERS = 12
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_UUID = re.compile(r"^[a-f0-9]{32}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS circle_members (
    token_hash TEXT PRIMARY KEY, role TEXT NOT NULL, ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS circle_invites (
    code_hash TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL
);
CREATE TABLE IF NOT EXISTS circle_requests (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, from_hash TEXT NOT NULL, from_name TEXT NOT NULL, kind TEXT NOT NULL,
    summary TEXT NOT NULL, score INTEGER NOT NULL, alert INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
    answered_hash TEXT, answered_name TEXT, answered_at REAL, note TEXT, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS circle_requests_ts ON circle_requests(ts DESC);
CREATE TABLE IF NOT EXISTS caregiver_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, device TEXT NOT NULL, action TEXT NOT NULL, target TEXT
);
"""

EVENT_LABELS = {
    "known_threat": "Known scam or malware site", "remote_access": "Remote-control software",
    "remote_control": "Remote-control software", "credential_harvest": "Fake sign-in or payment page",
    "fake_support": "Fake tech support", "tech_support": "Fake tech support",
    "payment_scam": "Gift card or crypto payment request", "impersonation": "Pretending to be a known company",
    "scam_call": "Scam call", "suspicious": "Suspicious site",
}


class InviteBody(BaseModel):
    name: str = Field(default="", max_length=60)
    role: str = Field(default="verifier", max_length=20)


class JoinBody(BaseModel):
    code: str = Field(min_length=6, max_length=40)
    name: str = Field(min_length=1, max_length=60)


class AskBody(BaseModel):
    kind: str = "other"
    summary: str = Field(min_length=1, max_length=300)
    score: int = Field(default=0, ge=0, le=100)


class AnswerBody(BaseModel):
    verdict: str
    note: str = Field(default="", max_length=200)


class HoldBody(BaseModel):
    decision: str


class RoleBody(BaseModel):
    role: str


def _code_hash(code: str) -> str:
    return hashlib.sha256(("circle-invite:" + re.sub(r"[^A-Z0-9]", "", code.upper())).encode()).hexdigest()


class CircleStore:
    def __init__(self, conn: sqlite3.Connection, tokens: TokenStore, node: str = "guardian"):
        self.conn, self.tokens, self.node = conn, tokens, node
        conn.executescript(SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(circle_invites)").fetchall()}
        if "role" not in cols:                                   # invites made before caregivers existed are verifier invites
            conn.execute("ALTER TABLE circle_invites ADD COLUMN role TEXT NOT NULL DEFAULT 'verifier'")
        conn.commit()

    # ------------------------------------------------------------ members
    def _hash(self, device_id: int) -> str | None:
        r = self.conn.execute("SELECT token_hash FROM api_devices WHERE id=?", (device_id,)).fetchone()
        return r[0] if r else None

    def role(self, device_id: int) -> str:
        r = self.conn.execute("SELECT m.role FROM circle_members m JOIN api_devices d ON d.token_hash=m.token_hash WHERE d.id=?",
                              (device_id,)).fetchone()
        return r[0] if r else "owner"

    def role_by_hash(self, token_hash: str) -> str:
        """The role for a feature-layer device id (the token hash), for people.caregiver_guard."""
        r = self.conn.execute("SELECT role FROM circle_members WHERE token_hash=?", (token_hash,)).fetchone()
        return r[0] if r else "owner"

    # ------------------------------------------------------------ the caregiver log (#23)
    def _name_for(self, device: str | int) -> str:
        if isinstance(device, int):
            r = self.conn.execute("SELECT name FROM api_devices WHERE id=?", (device,)).fetchone()
        else:
            r = self.conn.execute("SELECT name FROM api_devices WHERE token_hash=?", (device,)).fetchone()
        return r[0] if r else str(device)[:12]

    def log_caregiver(self, device: str | int, action: str, target: str | None = None) -> None:
        """`device` is a Device id (circle routes) or a token hash (the feature layer's caregiver_guard)."""
        self.conn.execute("INSERT INTO caregiver_log(ts, device, action, target) VALUES (?,?,?,?)",
                          (time.time(), self._name_for(device)[:60], action[:60], (" ".join(redact(str(target)).text.split())[:120] if target else None)))
        self.conn.execute("DELETE FROM caregiver_log WHERE ts<?", (time.time() - CAREGIVER_LOG_DAYS * 86400,))
        self.conn.commit()

    def caregiver_log(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute("SELECT ts, device, action, target FROM caregiver_log ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [{"ts": r[0], "who": r[1], "action": r[2], "target": r[3], "refused": r[2].endswith("(refused)")} for r in rows]

    def ask_by_hash(self, token_hash: str, kind: str, summary: str, score: int) -> dict | None:
        """A request raised on behalf of a phone known by its token hash (people.scan's 'Is this really you?')."""
        r = self.conn.execute("SELECT id, name, kind, created_at, last_seen FROM api_devices WHERE token_hash=? AND revoked=0", (token_hash,)).fetchone()
        if not r:
            return None
        return self.add_request(Device(*r), kind, summary, score, alert=True)

    def set_role(self, device_id: int, role: str) -> bool:
        th = self._hash(device_id)
        if role not in ROLES or not th:
            return False
        self.conn.execute("INSERT INTO circle_members(token_hash, role, ts) VALUES (?,?,?) ON CONFLICT(token_hash) "
                          "DO UPDATE SET role=excluded.role, ts=excluded.ts", (th, role, time.time()))
        self.conn.commit()
        return True

    def members(self, me: int | None = None) -> list[dict]:
        rows = self.conn.execute(
            "SELECT d.id, d.name, d.kind, d.created_at, d.last_seen, COALESCE(m.role, 'owner') FROM api_devices d "
            "LEFT JOIN circle_members m ON m.token_hash=d.token_hash WHERE d.revoked=0 AND d.kind='phone' ORDER BY d.id").fetchall()
        return [{"id": r[0], "name": r[1], "joined": r[3], "last_seen": r[4], "role": r[5], "you": r[0] == me} for r in rows]

    def devices(self) -> list[dict]:
        """The protected person's other linked devices (browser extension, desktop agent)."""
        rows = self.conn.execute("SELECT name, kind, last_seen FROM api_devices WHERE revoked=0 AND kind!='phone' ORDER BY id").fetchall()
        return [{"name": r[0], "kind": r[1], "last_seen": r[2]} for r in rows]

    # ------------------------------------------------------------ invites
    def invite(self, name: str, role: str = "verifier") -> tuple[str, float]:
        if role not in INVITE_ROLES:
            raise ValueError("An invite is for a verifier or a caregiver")
        now = time.time()
        self.conn.execute("DELETE FROM circle_invites WHERE expires_at<? OR used_at IS NOT NULL", (now,))
        raw = "".join(secrets.choice(ALPHABET) for _ in range(10))
        code = raw[:5] + "-" + raw[5:]
        self.conn.execute("INSERT INTO circle_invites(code_hash, name, created_at, expires_at, role) VALUES (?,?,?,?,?)",
                          (_code_hash(code), name.strip()[:60], now, now + INVITE_TTL, role))
        self.conn.commit()
        return code, now + INVITE_TTL

    def pending_invites(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM circle_invites WHERE used_at IS NULL AND expires_at>?", (time.time(),)).fetchone()[0]

    def join(self, code: str, name: str) -> tuple[Device, str, str] | None:
        now = time.time()
        ch = _code_hash(code)
        row = self.conn.execute("SELECT role, name FROM circle_invites WHERE code_hash=? AND used_at IS NULL AND expires_at>?", (ch, now)).fetchone()
        cur = self.conn.execute("UPDATE circle_invites SET used_at=? WHERE code_hash=? AND used_at IS NULL AND expires_at>?", (now, ch, now))
        self.conn.commit()
        if cur.rowcount != 1 or not row:
            return None
        role = row[0] if row[0] in INVITE_ROLES else "verifier"
        preset = (row[1] or "").strip()[:60]
        dev_name = preset or (name or "Phone").strip()[:60] or "Phone"
        # Re-pairing a person the admin named on the invite replaces that person's old phone. Only the admin's own
        # name on the invite can do that: a name typed by whoever redeems the code never removes anyone's device.
        if preset:
            old_hashes = [r[0] for r in self.conn.execute(
                "SELECT token_hash FROM api_devices WHERE kind='phone' AND LOWER(name)=LOWER(?)", (preset,)
            ).fetchall()]
            for oh in old_hashes:
                self.conn.execute("DELETE FROM circle_members WHERE token_hash=?", (oh,))
                self.conn.execute("DELETE FROM api_devices WHERE token_hash=?", (oh,))
            self.conn.commit()
        dev, token = self.tokens.mint(dev_name, "phone")
        self.set_role(dev.id, role)
        return dev, token, role

    # ------------------------------------------------------------ requests
    def _expire(self) -> None:
        now = time.time()
        self.conn.execute("UPDATE circle_requests SET status='expired', updated=? WHERE status='open' AND ts<?", (now, now - REQUEST_TTL))
        self.conn.commit()

    def add_request(self, d: Device, kind: str, summary: str, score: int, alert: bool = False) -> dict:
        now = time.time()
        rid = uuid.uuid4().hex
        text = " ".join(redact(summary).text.split())[:300]
        self.conn.execute(
            "INSERT INTO circle_requests(id, ts, from_hash, from_name, kind, summary, score, alert, status, updated) "
            "VALUES (?,?,?,?,?,?,?,?,'open',?)",
            (rid, now, self._hash(d.id) or "", d.name, kind if kind in KINDS else "other", text, max(0, min(100, int(score))), int(alert), now))
        self.conn.commit()
        return {"id": rid, "summary": text}

    def answer(self, rid: str, d: Device, verdict: str, note: str) -> str | None:
        """Returns None on success, otherwise the reason it was refused."""
        self._expire()
        row = self.conn.execute("SELECT from_hash, status FROM circle_requests WHERE id=?", (rid,)).fetchone()
        if not row:
            return "missing"
        if row[1] != "open":
            return "closed"
        if row[0] == self._hash(d.id):
            return "own"
        now = time.time()
        self.conn.execute("UPDATE circle_requests SET status=?, answered_hash=?, answered_name=?, answered_at=?, note=?, updated=? WHERE id=?",
                          (verdict, self._hash(d.id), d.name, now, " ".join(redact(note).text.split())[:200], now, rid))
        self.conn.commit()
        return None

    def requests(self, me: int | None = None, limit: int = 30) -> list[dict]:
        self._expire()
        mine = self._hash(me) if me is not None else None
        rows = self.conn.execute(
            "SELECT id, ts, from_hash, from_name, kind, summary, score, alert, status, answered_name, answered_at, note "
            "FROM circle_requests ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r[0], "ts": r[1], "from": r[3], "from_you": bool(mine) and r[2] == mine, "kind": r[4], "summary": r[5],
                 "score": r[6], "alert": bool(r[7]), "status": r[8], "answered_by": r[9], "answered_at": r[10], "note": r[11] or ""}
                for r in rows]

    # ------------------------------------------------------------ replication
    def export(self) -> dict:
        since = time.time() - 30 * 86400
        return {
            "members": [{"token_hash": r[0], "role": r[1], "ts": r[2]}
                        for r in self.conn.execute("SELECT token_hash, role, ts FROM circle_members").fetchall()],
            "requests": [dict(zip(("id", "ts", "from_hash", "from_name", "kind", "summary", "score", "alert", "status",
                                   "answered_hash", "answered_name", "answered_at", "note", "updated"), r))
                         for r in self.conn.execute(
                             "SELECT id, ts, from_hash, from_name, kind, summary, score, alert, status, answered_hash, answered_name, "
                             "answered_at, note, updated FROM circle_requests WHERE ts>? ORDER BY ts DESC LIMIT 500", (since,)).fetchall()],
        }

    def import_(self, exp: Any) -> dict:
        res = {"members": 0, "requests": 0}
        if not isinstance(exp, dict):
            return res
        horizon = time.time() + 300
        for row in (exp.get("members") or [])[:500]:
            if not isinstance(row, dict) or row.get("role") not in ROLES or not _HEX64.match(str(row.get("token_hash", ""))):
                continue
            try:
                ts = float(row.get("ts", 0))
            except (TypeError, ValueError):
                continue
            local = self.conn.execute("SELECT ts FROM circle_members WHERE token_hash=?", (row["token_hash"],)).fetchone()
            if ts > horizon or (local and local[0] >= ts):
                continue
            self.conn.execute("INSERT INTO circle_members(token_hash, role, ts) VALUES (?,?,?) ON CONFLICT(token_hash) "
                              "DO UPDATE SET role=excluded.role, ts=excluded.ts", (row["token_hash"], row["role"], ts))
            res["members"] += 1
        for row in (exp.get("requests") or [])[:500]:
            if not isinstance(row, dict) or not _UUID.match(str(row.get("id", ""))):
                continue
            status = row.get("status")
            if status not in ("open", "expired", *VERDICTS) or row.get("kind") not in KINDS:
                continue
            try:
                ts, updated, score = float(row["ts"]), float(row["updated"]), max(0, min(100, int(row.get("score", 0))))
                answered_at = float(row["answered_at"]) if row.get("answered_at") is not None else None
            except (KeyError, TypeError, ValueError):
                continue
            local = self.conn.execute("SELECT updated FROM circle_requests WHERE id=?", (row["id"],)).fetchone()
            if updated > horizon or (local and local[0] >= updated):
                continue
            # redact again on the way in: a peer is trusted for availability, not to hold this node to its privacy rules
            summary = " ".join(redact(str(row.get("summary") or "")).text.split())[:300]
            note = " ".join(redact(str(row.get("note") or "")).text.split())[:200]
            self.conn.execute(
                "INSERT INTO circle_requests(id, ts, from_hash, from_name, kind, summary, score, alert, status, answered_hash, "
                "answered_name, answered_at, note, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "status=excluded.status, answered_hash=excluded.answered_hash, answered_name=excluded.answered_name, "
                "answered_at=excluded.answered_at, note=excluded.note, updated=excluded.updated",
                (row["id"], ts, str(row.get("from_hash") or "")[:64], str(row.get("from_name") or "")[:60], row["kind"], summary, score,
                 int(bool(row.get("alert"))), status, (str(row["answered_hash"])[:64] if row.get("answered_hash") else None),
                 (str(row["answered_name"])[:60] if row.get("answered_name") else None), answered_at, note, updated))
            res["requests"] += 1
        self.conn.commit()
        return res


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def dashboard(conn: sqlite3.Connection, db, store: CircleStore, app_state) -> dict:
    """Counts only. No domains, no numbers: the same view is safe to show a verifier."""
    now = time.time()
    days = [_day(now - i * 86400) for i in range(6, -1, -1)]
    series = {d: {"day": d, "checked": 0, "stopped": 0, "held": 0, "calls": 0} for d in days}
    for r in db.stats(7):
        if r["day"] in series:
            series[r["day"]]["checked"], series[r["day"]]["stopped"] = r["queries"], r["stopped"]
    since = now - 7 * 86400
    scam_calls = 0
    for ts, status, category in conn.execute("SELECT ts, status, category FROM events WHERE ts>?", (since,)).fetchall():
        d = _day(ts)
        if d not in series:
            continue
        if category == "scam_call":
            scam_calls += 1
            series[d]["calls"] += 1
        elif status in ("pending", "approved", "denied"):
            series[d]["held"] += 1
    reports = 0
    try:
        reports = conn.execute("SELECT COUNT(*) FROM caller_reports WHERE created_at>?", (since,)).fetchone()[0]
    except sqlite3.OperationalError:
        pass
    tactics = []
    try:
        cutoff = time.strftime("%Y-%m-%d", time.gmtime(now - 30 * 86400))
        for tag, n in conn.execute("SELECT tag, SUM(n) FROM pattern_daily WHERE day>=? GROUP BY tag ORDER BY SUM(n) DESC LIMIT 6", (cutoff,)).fetchall():
            if tag in attackshape.TAGS:
                tactics.append({"tag": tag, "label": attackshape.TAGS[tag][1], "n": n})
    except sqlite3.OperationalError:
        pass
    recent = [{"ts": r[0], "device": r[1], "label": EVENT_LABELS.get(r[2] or "", "On the block list" if not r[2] else "Suspicious site"),
               "status": r[3], "score": r[4]}
              for r in conn.execute("SELECT ts, device_name, category, status, score FROM events ORDER BY ts DESC LIMIT 12").fetchall()]
    watch = getattr(app_state, "watch", None)
    warnings = 0
    if watch is not None:
        try:
            warnings = len(watch.items(50, tier="official", days=7))
        except Exception:
            warnings = 0
    week = list(series.values())
    members = store.members()
    reqs = store.requests(limit=100)
    return {
        "node": store.node,
        "week": week,
        "totals": {"checked": sum(d["checked"] for d in week), "stopped": sum(d["stopped"] for d in week),
                   "held": sum(d["held"] for d in week), "scam_calls": scam_calls, "numbers_reported": reports,
                   "warnings": warnings,
                   **({f"{k}_blocked": n for k, n in cats.totals().items()} if (cats := getattr(app_state, "categories", None)) is not None else {})},
        "pending_holds": conn.execute("SELECT COUNT(*) FROM events WHERE status='pending'").fetchone()[0],
        "tactics": tactics,
        "recent": recent,
        "circle": {"verifiers": sum(1 for m in members if m["role"] == "verifier"), "members": len(members),
                   "caregivers": sum(1 for m in members if m["role"] == "caregiver"),
                   "open_requests": sum(1 for r in reqs if r["status"] == "open")},
        "devices": store.devices(),
        "network": nw.summary() if (nw := getattr(app_state, "netwatch", None)) is not None else {"devices": 0, "new": 0},
    }


def mount_circle(app: FastAPI, *, conn: sqlite3.Connection, db, tokens: TokenStore, require_auth: Callable,
                 notify: Optional[Callable[[str, str], Any]] = None, node: str = "guardian") -> CircleStore:
    store = CircleStore(conn, tokens, node)
    notify = notify or (lambda title, msg: None)
    attempts: dict[str, deque] = defaultdict(deque)
    app.state.circle = store

    async def device(authorization: str | None = Header(default=None)) -> Device:
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok)
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        return d

    def holds() -> list[dict]:
        return [{"id": e["id"], "ts": e["ts"], "device": e["device_name"], "label": EVENT_LABELS.get(e["category"] or "", "Suspicious site"),
                 "domain": e["host"], "score": e["score"], "reasons": e["reasons"][:3]} for e in db.list_events("pending", 20)]

    r = APIRouter(prefix="/api/circle", tags=["circle"])

    def _log(d: Device, role: str, action: str, target: str | None = None) -> None:
        if role == "caregiver":
            store.log_caregiver(d.id, action, target)

    @r.get("")
    def view(d: Device = Depends(device)):
        role = store.role(d.id)
        _log(d, role, "read_circle")
        return {"me": {"id": d.id, "name": d.name, "role": role, "can_decide": role == "verifier",
                       "barred": list(CAREGIVER_BARRED) if role == "caregiver" else []},
                "members": store.members(d.id), "requests": store.requests(d.id),
                # the protected person sees that something is held; a verifier sees what, and decides; a caregiver sees what
                "holds": holds() if role in ("verifier", "caregiver") else [], "holds_waiting": len(db.list_events("pending", 20)),
                "pending_invites": store.pending_invites()}

    @r.get("/dashboard")
    def dash(d: Device = Depends(device)):
        role = store.role(d.id)
        _log(d, role, "read_dashboard")
        return {**dashboard(conn, db, store, app.state), "me": {"name": d.name, "role": role}}

    @r.post("/invite")
    def invite(body: InviteBody, d: Device = Depends(device)):
        if store.role(d.id) != "owner":
            raise HTTPException(403, "Only the protected person's phone can invite someone")
        if len(store.members()) >= MAX_MEMBERS:
            raise HTTPException(409, "The circle is full. Remove someone first.")
        if body.role not in INVITE_ROLES:
            raise HTTPException(400, "An invite is for a verifier or a caregiver")
        code, expires = store.invite(body.name, body.role)
        return {"code": code, "expires_at": expires, "role": body.role}

    @r.get("/caregiver_log")
    def caregiver_log_view(d: Device = Depends(device)):
        role = store.role(d.id)
        if role == "caregiver":
            raise HTTPException(403, "The caregiver log is for the family's verifiers")
        entries = store.caregiver_log()
        return {"log": [{"ts": e["ts"], "device": e["who"], "action": e["action"], "target": e["target"]} for e in entries],
                "entries": entries, "caregivers": [m for m in store.members(d.id) if m["role"] == "caregiver"],
                "barred": list(CAREGIVER_BARRED)}

    @r.post("/join")
    def join(body: JoinBody, request: Request):
        ip = request.client.host if request.client else "?"
        now = time.time()
        if len(attempts) > 2000:
            attempts.clear()
        window = attempts[ip]
        while window and window[0] < now - 600:
            window.popleft()
        if len(window) >= 8:
            raise HTTPException(429, "Too many attempts. Wait ten minutes and try again.")
        window.append(now)
        got = store.join(body.code, body.name)
        if not got:
            raise HTTPException(403, "That invite code is wrong, already used, or older than a day")
        dev, token, role = got
        notify("Security Center", f"{dev.name} joined the trusted circle as a {role}.")
        return {"token": token, "device_id": dev.id, "name": dev.name, "role": role}

    @r.delete("/members/{device_id}")
    def remove(device_id: int, d: Device = Depends(device)):
        if store.role(d.id) != "owner":
            raise HTTPException(403, "Only the protected person's phone can remove someone")
        if device_id == d.id:
            raise HTTPException(400, "You cannot remove your own phone here")
        if not any(m["id"] == device_id for m in store.members()) or not tokens.revoke(device_id):
            raise HTTPException(404, "No such person in the circle")
        return {"ok": True}

    @r.post("/ask")
    def ask(body: AskBody, d: Device = Depends(device)):
        if body.kind not in KINDS:
            raise HTTPException(400, "Unknown kind")
        out = store.add_request(d, body.kind, body.summary, body.score)
        _log(d, store.role(d.id), "ask", body.kind)
        notify("Security Center", f"{d.name} asks: is this safe? Open Security Center to answer.")
        return {"ok": True, **out}

    @r.post("/requests/{rid}/answer")
    def answer(rid: str, body: AnswerBody, d: Device = Depends(device)):
        if body.verdict not in VERDICTS:
            raise HTTPException(400, "The answer is safe or scam")
        why = store.answer(rid, d, body.verdict, body.note)
        if why == "missing":
            raise HTTPException(404, "That request no longer exists")
        if why == "closed":
            raise HTTPException(409, "That request was already answered")
        if why == "own":
            raise HTTPException(403, "Someone else in the circle has to answer your request")
        _log(d, store.role(d.id), "answer_request", body.verdict)
        return {"ok": True}

    @r.post("/holds/{event_id}")
    def decide(event_id: int, body: HoldBody, d: Device = Depends(device)):
        role = store.role(d.id)
        if role == "caregiver":
            store.log_caregiver(d.id, "decide_hold (refused)", f"event {event_id}: {body.decision}")
            raise HTTPException(403, CAREGIVER_REFUSED)
        if role != "verifier":
            raise HTTPException(403, "A held site is decided by a verifier, not by the phone it protects")
        if body.decision not in ("approve", "deny"):
            raise HTTPException(400, "The decision is approve or deny")
        e = db.get_event(event_id)
        if not e:
            raise HTTPException(404, "That alert no longer exists")
        if e["status"] != "pending":
            raise HTTPException(409, "That alert was already decided")
        if body.decision == "approve":
            db.add_override(e["registered_domain"], "allow", e["device_id"], 86400)      # a day; permanent allows stay with the admin
            db.decide_event(event_id, "approved")
        else:
            db.add_override(e["registered_domain"], "block", e["device_id"], None)
            db.decide_event(event_id, "denied")
        return {"ok": True}

    app.include_router(r)

    a = APIRouter(prefix="/api/admin/circle", tags=["admin-panel"], dependencies=[Depends(require_auth)])
    # Part 8: once the household turns on "Confirm admin changes", a role change needs a fresh presence token
    # (X-Guardian-Presence: password re-entry or "Approve on your phone"); until then it works as before.
    try:
        from ..guardian_features.identity import admin_presence
        role_presence = admin_presence("circle_role")
    except ImportError:
        async def role_presence() -> dict:
            return {"presence": "unavailable"}

    @a.get("")
    def admin_view():
        return {"members": store.members(), "devices": store.devices(), "requests": store.requests(limit=60),
                "pending_invites": store.pending_invites(), "dashboard": dashboard(conn, db, store, app.state)}

    @a.post("/invite")
    def admin_invite(body: InviteBody):
        if body.role not in INVITE_ROLES:
            raise HTTPException(400, "An invite is for a verifier or a caregiver")
        code, expires = store.invite(body.name, body.role)
        return {"code": code, "expires_at": expires, "role": body.role}

    @a.get("/caregiver_log")
    def admin_caregiver_log():
        entries = store.caregiver_log()
        return {"log": [{"ts": e["ts"], "device": e["who"], "action": e["action"], "target": e["target"]} for e in entries],
                "entries": entries, "barred": list(CAREGIVER_BARRED)}

    @a.post("/members/{device_id}/role")
    def admin_role(device_id: int, body: RoleBody, pres: dict = Depends(role_presence)):
        if body.role not in ROLES or not any(m["id"] == device_id for m in store.members()) or not store.set_role(device_id, body.role):
            raise HTTPException(400, "No such phone, or unknown role")
        try:
            from ..guardian_features.identity import record_circle_role
            record_circle_role(app, pres, f"{store._name_for(device_id)} -> {body.role}")
        except ImportError:
            pass
        return {"ok": True, "presence": pres.get("presence")}

    @a.delete("/members/{device_id}")
    def admin_remove(device_id: int):
        if not any(m["id"] == device_id for m in store.members()) or not tokens.revoke(device_id):
            raise HTTPException(404, "No such phone")
        return {"ok": True}

    @app.get("/pair", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/pair/{code_path}", response_class=HTMLResponse, include_in_schema=False)
    def pair_landing(request: Request, code_path: str = "", code: str = "", name: str = ""):
        # The link always pairs with THIS node (the address the page was opened on): a pairing page must never be
        # usable to send someone's phone to another server. The role comes from the invite itself, on redeem.
        raw_code = "".join(ch for ch in (code_path or code).strip().upper() if ch.isalnum() or ch == "-")[:24]
        base_srv = str(request.base_url).rstrip("/")
        params = {"code": raw_code, "server": base_srv}
        # Part 9 P1: while this node serves its own https name (guardian_features/certs.py), the link carries that
        # name first, so a production app (https only) can link; the address the page was opened on stays the backup
        certs = getattr(request.app.state, "certs", None)
        https_url = certs.serving_url() if certs is not None else None
        if https_url and https_url != base_srv:
            params = {"code": raw_code, "server": https_url}
            if base_srv.startswith("https://"):
                params["backup"] = base_srv
            base_srv = https_url
        if name.strip():
            params["name"] = name.strip()[:60]
        deep_link = "guardian://pair?" + urllib.parse.urlencode(params)
        esc_code = html.escape(raw_code)
        esc_srv = html.escape(base_srv)
        esc_link = html.escape(deep_link, quote=True)
        js_link = json.dumps(deep_link).replace("<", "\\u003c")     # a JS string, not HTML: no entity-escaping
        return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Link Device · Guardian Security Center</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #070B14; color: #F8FAFC; margin: 0; padding: 24px; display: flex; align-items: center; justify-content: center; min-height: 90vh; }}
  .card {{ max-width: 420px; width: 100%; background: #111A2E; border: 1px solid #2DD4BF55; border-radius: 22px; padding: 28px 24px; text-align: center; box-shadow: 0 12px 32px rgba(0,0,0,0.45); }}
  h1 {{ font-size: 22px; margin: 0 0 8px; color: #2DD4BF; }}
  p {{ font-size: 14px; color: #94A3B8; line-height: 1.5; margin: 0 0 20px; }}
  .code {{ font-family: ui-monospace, monospace; font-size: 28px; font-weight: 800; letter-spacing: 3px; background: #070B14; color: #38BDF8; padding: 14px 18px; border-radius: 14px; border: 1px solid #38BDF844; margin: 16px 0; user-select: all; }}
  .btn {{ display: block; background: #2DD4BF; color: #070B14; font-weight: 800; font-size: 16px; text-decoration: none; padding: 15px 20px; border-radius: 14px; margin-top: 16px; }}
  .sub {{ font-size: 12px; color: #64748B; margin-top: 16px; word-break: break-all; }}
</style>
<script>
  window.onload = function() {{
    setTimeout(function() {{ window.location.href = {js_link}; }}, 150);
  }};
</script>
</head><body><div class="card">
  <h1>Guardian Device Pairing</h1>
  <p>Opening the Guardian Security Center app automatically to link your device…</p>
  <div class="code">{esc_code}</div>
  <a class="btn" href="{esc_link}">Open Guardian App</a>
  <div class="sub">Node: {esc_srv}<br>If the app does not open automatically, tap the button above or type the pairing code into Guardian → Settings.</div>
</div></body></html>""")

    app.include_router(a)
    return store
