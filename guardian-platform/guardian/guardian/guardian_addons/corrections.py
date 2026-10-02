"""Corrections: the loop that turns real-world snags into fixes.

Someone using the app hits one of three things, and reports it in two taps:

    false_alarm   a call, message or site was flagged and was fine
    missed        a scam got through without a warning
    problem       the app itself got in the way (a hang, a confusing screen, a crash)

The report carries what the engine saw (kind, score, cue keys, the matched phrases), an optional note, and the
app build. No phone number, no transcript, no sender; the note is redacted on arrival. Reports land in
/admin -> Corrections, where a person decides what to do with each:

    mute        stop a matched phrase counting as evidence, everywhere (node, phones, message checks).
                Muted phrases are exact matched phrases, never patterns, so a mute cannot hide anything
                wider than what was reported. Reversible.
    propose     put a missed scam phrase into the tactics review queue for a signal
    resolve     fixed some other way (a note says how); dismiss: not acting on it

The phone sees the outcome of its own reports, and picks up muted phrases with the learned cues
(GET /api/calls/cues). Corrections and mutes replicate between nodes.

    POST /api/corrections                      device token
    GET  /api/corrections/mine                 device token
    GET  /api/admin/corrections                dashboard session
    POST /api/admin/corrections/{id}           {action, phrase?, signal?, note?}
    POST /api/admin/corrections/mutes          {phrase, on}
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from . import cues
from .redact import redact
from .tokens import Device, TokenStore

KINDS = ("call", "message", "site", "app")
VERDICTS = ("false_alarm", "missed", "problem")
STATUSES = ("open", "applied", "resolved", "dismissed")
_UUID = re.compile(r"^[a-f0-9]{32}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS corrections (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, device_hash TEXT NOT NULL, device_name TEXT NOT NULL, kind TEXT NOT NULL,
    verdict TEXT NOT NULL, score INTEGER NOT NULL, cues TEXT NOT NULL, evidence TEXT NOT NULL, note TEXT NOT NULL,
    build TEXT NOT NULL, status TEXT NOT NULL, resolution TEXT NOT NULL DEFAULT '', updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS corrections_ts ON corrections(ts DESC);
CREATE TABLE IF NOT EXISTS muted_phrases (
    phrase TEXT PRIMARY KEY, present INTEGER NOT NULL, ts REAL NOT NULL
);
"""


class CorrectionBody(BaseModel):
    kind: str
    verdict: str
    score: int = Field(default=0, ge=0, le=100)
    cues: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field(default="", max_length=500)
    build: str = Field(default="", max_length=40)


class ActionBody(BaseModel):
    action: str
    phrase: Optional[str] = Field(default=None, max_length=200)
    signal: Optional[str] = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=300)


class MuteBody(BaseModel):
    phrase: str = Field(min_length=2, max_length=200)
    on: bool = True


def _clean(text: str, limit: int) -> str:
    return " ".join(redact(text or "").text.split())[:limit]


def _phrase(text: str) -> str:
    return " ".join((text or "").lower().split())[:200]


class CorrectionStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()
        self.reload()

    # ------------------------------------------------------------ mutes
    def muted(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT phrase FROM muted_phrases WHERE present=1 ORDER BY phrase").fetchall()]

    def reload(self) -> int:
        m = self.muted()
        cues.set_muted(m)
        return len(m)

    def mute(self, phrase: str, on: bool = True) -> str:
        p = _phrase(phrase)
        self.conn.execute("INSERT INTO muted_phrases(phrase, present, ts) VALUES (?,?,?) ON CONFLICT(phrase) DO UPDATE SET "
                          "present=excluded.present, ts=excluded.ts", (p, int(on), time.time()))
        self.conn.commit()
        self.reload()
        return p

    def version(self) -> float:
        return float(self.conn.execute("SELECT COALESCE(MAX(ts), 0) FROM muted_phrases").fetchone()[0])

    # ------------------------------------------------------------ reports
    def add(self, device_hash: str, device_name: str, b: CorrectionBody) -> dict:
        rid, now = uuid.uuid4().hex, time.time()
        known = {s.key for s in cues.SIGNALS} | {"combo", "link"}
        keys = [k for k in b.cues if k in known][:20]
        evidence = [_clean(e, 120) for e in b.evidence if e.strip()][:20]
        self.conn.execute(
            "INSERT INTO corrections(id, ts, device_hash, device_name, kind, verdict, score, cues, evidence, note, build, status, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,'open',?)",
            (rid, now, device_hash, device_name[:60], b.kind, b.verdict, b.score, json.dumps(keys), json.dumps(evidence),
             _clean(b.note, 500), re.sub(r"[^\w.+() -]", "", b.build)[:40], now))
        self.conn.commit()
        return {"id": rid}

    def _row(self, r) -> dict:
        return {"id": r[0], "ts": r[1], "device": r[3], "kind": r[4], "verdict": r[5], "score": r[6], "cues": json.loads(r[7]),
                "evidence": json.loads(r[8]), "note": r[9], "build": r[10], "status": r[11], "resolution": r[12], "updated": r[13]}

    _COLS = "id, ts, device_hash, device_name, kind, verdict, score, cues, evidence, note, build, status, resolution, updated"

    def list(self, status: str | None = None, device_hash: str | None = None, limit: int = 100) -> list[dict]:
        q, args = f"SELECT {self._COLS} FROM corrections", []
        where = []
        if status:
            where.append("status=?"); args.append(status)
        if device_hash:
            where.append("device_hash=?"); args.append(device_hash)
        if where:
            q += " WHERE " + " AND ".join(where)
        return [self._row(r) for r in self.conn.execute(q + " ORDER BY ts DESC LIMIT ?", (*args, limit)).fetchall()]

    def get(self, rid: str) -> dict | None:
        r = self.conn.execute(f"SELECT {self._COLS} FROM corrections WHERE id=?", (rid,)).fetchone()
        return self._row(r) if r else None

    def close(self, rid: str, status: str, resolution: str) -> None:
        self.conn.execute("UPDATE corrections SET status=?, resolution=?, updated=? WHERE id=?", (status, resolution[:300], time.time(), rid))
        self.conn.commit()

    def counts(self) -> dict:
        out = {v: 0 for v in VERDICTS}
        out["open"] = 0
        for verdict, status, n in self.conn.execute("SELECT verdict, status, COUNT(*) FROM corrections GROUP BY verdict, status").fetchall():
            out[verdict] = out.get(verdict, 0) + n
            if status == "open":
                out["open"] += n
        return out

    # ------------------------------------------------------------ replication
    def export(self) -> dict:
        since = time.time() - 90 * 86400
        cols = self._COLS.split(", ")
        return {"corrections": [dict(zip(cols, r)) for r in self.conn.execute(
                    f"SELECT {self._COLS} FROM corrections WHERE ts>? ORDER BY ts DESC LIMIT 1000", (since,)).fetchall()],
                "muted": [{"phrase": r[0], "present": bool(r[1]), "ts": r[2]}
                          for r in self.conn.execute("SELECT phrase, present, ts FROM muted_phrases").fetchall()]}

    def import_(self, exp: Any) -> dict:
        res = {"corrections": 0, "muted": 0}
        if not isinstance(exp, dict):
            return res
        horizon = time.time() + 300
        for row in (exp.get("corrections") or [])[:1000]:
            if not isinstance(row, dict) or not _UUID.match(str(row.get("id", ""))):
                continue
            if row.get("kind") not in KINDS or row.get("verdict") not in VERDICTS or row.get("status") not in STATUSES:
                continue
            try:
                ts, updated, score = float(row["ts"]), float(row["updated"]), max(0, min(100, int(row.get("score", 0))))
                keys = [str(k)[:40] for k in json.loads(row.get("cues") or "[]")][:20]
                evidence = [_clean(str(e), 120) for e in json.loads(row.get("evidence") or "[]")][:20]
            except (KeyError, TypeError, ValueError):
                continue
            local = self.conn.execute("SELECT updated FROM corrections WHERE id=?", (row["id"],)).fetchone()
            if updated > horizon or (local and local[0] >= updated):
                continue
            self.conn.execute(
                "INSERT INTO corrections(id, ts, device_hash, device_name, kind, verdict, score, cues, evidence, note, build, status, resolution, updated) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, resolution=excluded.resolution, updated=excluded.updated",
                (row["id"], ts, str(row.get("device_hash") or "")[:64], str(row.get("device_name") or "")[:60], row["kind"], row["verdict"], score,
                 json.dumps(keys), json.dumps(evidence), _clean(str(row.get("note") or ""), 500), str(row.get("build") or "")[:40],
                 row["status"], str(row.get("resolution") or "")[:300], updated))
            res["corrections"] += 1
        for row in (exp.get("muted") or [])[:2000]:
            if not isinstance(row, dict):
                continue
            p = _phrase(str(row.get("phrase", "")))
            try:
                ts = float(row.get("ts", 0))
            except (TypeError, ValueError):
                continue
            local = self.conn.execute("SELECT ts FROM muted_phrases WHERE phrase=?", (p,)).fetchone()
            if len(p) < 2 or ts > horizon or (local and local[0] >= ts):
                continue
            self.conn.execute("INSERT INTO muted_phrases(phrase, present, ts) VALUES (?,?,?) ON CONFLICT(phrase) DO UPDATE SET "
                              "present=excluded.present, ts=excluded.ts", (p, int(bool(row.get("present"))), ts))
            res["muted"] += 1
        self.conn.commit()
        if res["muted"]:
            self.reload()
        return res


def mount_corrections(app: FastAPI, *, conn: sqlite3.Connection, tokens: TokenStore, require_auth: Callable) -> CorrectionStore:
    store = CorrectionStore(conn)
    app.state.corrections = store

    async def device(authorization: str | None = Header(default=None)) -> Device:
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok)
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        return d

    def _hash(d: Device) -> str:
        r = conn.execute("SELECT token_hash FROM api_devices WHERE id=?", (d.id,)).fetchone()
        return r[0] if r else ""

    r = APIRouter(prefix="/api/corrections", tags=["corrections"])

    @r.post("")
    def report(body: CorrectionBody, d: Device = Depends(device)):
        if body.kind not in KINDS or body.verdict not in VERDICTS:
            raise HTTPException(400, "Unknown kind or verdict")
        recent = conn.execute("SELECT COUNT(*) FROM corrections WHERE device_hash=? AND ts>?", (_hash(d), time.time() - 3600)).fetchone()[0]
        if recent >= 30:
            raise HTTPException(429, "That is a lot of reports in an hour. Try again later.")
        return {"ok": True, **store.add(_hash(d), d.name, body)}

    @r.get("/mine")
    def mine(d: Device = Depends(device)):
        return {"items": [{k: c[k] for k in ("id", "ts", "kind", "verdict", "score", "evidence", "note", "status", "resolution", "updated")}
                          for c in store.list(device_hash=_hash(d), limit=30)]}

    app.include_router(r)

    a = APIRouter(prefix="/api/admin/corrections", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    @a.get("")
    def view(status: str | None = None):
        if status and status not in STATUSES:
            raise HTTPException(400, "Unknown status")
        return {"items": store.list(status=status), "counts": store.counts(), "muted": store.muted(),
                "signals": [{"key": s.key, "label": s.label} for s in cues.SIGNALS]}

    @a.post("/mutes")
    def set_mute(body: MuteBody):
        return {"ok": True, "phrase": store.mute(body.phrase, body.on), "muted": store.muted()}

    @a.post("/{rid}")
    def act(rid: str, body: ActionBody):
        c = store.get(rid)
        if not c:
            raise HTTPException(404, "No such report")
        if body.action == "mute":
            phrase = _phrase(body.phrase or "")
            if phrase not in [_phrase(e) for e in c["evidence"]]:
                raise HTTPException(400, "Only a phrase from this report can be muted here")
            store.mute(phrase)
            store.close(rid, "applied", body.note or f'Muted "{phrase}"')
        elif body.action == "propose":
            tactics = getattr(app.state, "tactics", None)
            if tactics is None or not body.phrase or not body.signal:
                raise HTTPException(400, "A phrase and a signal are needed")
            got = tactics.propose(body.signal, body.phrase, f"correction:{rid[:8]}", mined=False)
            if not got:
                raise HTTPException(400, "That phrase could not be proposed for that signal")
            store.close(rid, "applied", body.note or f'Proposed "{_phrase(body.phrase)}" for review in Tactics')
        elif body.action in ("resolve", "dismiss"):
            store.close(rid, "resolved" if body.action == "resolve" else "dismissed", body.note)
        elif body.action == "reopen":
            store.close(rid, "open", "")
        else:
            raise HTTPException(400, "Unknown action")
        return {"ok": True, "item": store.get(rid)}

    app.include_router(a)
    return store
