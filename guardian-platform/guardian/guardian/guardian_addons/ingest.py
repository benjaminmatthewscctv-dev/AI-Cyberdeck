"""Push-only ingest + Security Center back end.

Device-token routes (agents and phones; mTLS is enforced in front of these by Caddy):
    GET  /api/ingest/pubkey                    analysis public key + fingerprint (so a box can seal)
    POST /api/ingest/session                   one capture session: tags, sequence, indicators, sealed envelope
    GET  /api/ingest/tags                      the closed tag vocabulary (clients validate against it)

Dashboard-session routes (existing require_auth):
    GET  /api/center/overview                  counts, tags by day, cluster summary, corpus + pattern status
    GET  /api/center/signals?url=              URL-only signal breakdown for "check a site"
    GET  /api/clusters[?status=]               list clusters
    GET  /api/clusters/{id}                    cluster with indicators (households counted, never named)
    GET  /api/clusters/{id}/report?format=ic3|apwg|abuse
    POST /api/clusters/{id}/status             {status, notes?}
    POST /api/clusters/rebuild
    POST /api/admin/corpus                     upload the harness's metrics.json
    GET  /api/admin/corpus
    POST /api/admin/patterns                   upload derived patterns from the analysis environment
    GET  /api/admin/patterns
    POST /api/ingest/retention                 run retention now
    GET  /api/audit                            who exported what
    GET  /center                               the Security Center page

There is deliberately no HTTP route that returns a session envelope. Envelopes leave the box only
through `python -m guardian.guardian_addons.ingest export` run over SSH, and they are sealed
anyway. Retention deletes envelopes after INGEST_RETENTION_DAYS; the daily tag counts (pattern
rows) persist — those are the derived data the product runs on.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field, field_validator

from . import attackshape, sealed, signals
from .clusters import INDICATOR_KINDS, ClusterStore, normalize
from .tokens import TokenStore

log = logging.getLogger("guardian.ingest")
STATIC = Path(__file__).resolve().parents[1] / "static"
MAX_ENVELOPE = 2 * 1024 * 1024
RETENTION_DAYS = int(os.environ.get("INGEST_RETENTION_DAYS", "7"))
PANIC_STEPS = [
    "Hang up. If they call back, don't answer.",
    "Don't install anything, don't read out any code, don't go to the bank or a store.",
    "If someone is controlling your computer, turn it off at the wall.",
    "Your trusted contact has been told. Wait for their call, or call them yourself.",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    household TEXT NOT NULL,            -- sha256 of the client's pseudonym, never the pseudonym itself
    device_kind TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- call | desktop | browser
    started_at REAL, ended_at REAL,
    tags TEXT NOT NULL,                 -- json list, closed vocabulary
    sequence TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL,
    level TEXT NOT NULL,
    envelope BLOB,                      -- sealed, deleted at retention
    envelope_fp TEXT,                   -- fingerprint of the key it was sealed to
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_ts ON sessions(ts DESC);
CREATE TABLE IF NOT EXISTS pattern_daily (
    day TEXT NOT NULL, tag TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, tag, kind)
);
CREATE TABLE IF NOT EXISTS sequence_daily (
    day TEXT NOT NULL, sequence TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, sequence)
);
CREATE TABLE IF NOT EXISTS admin_blobs (k TEXT PRIMARY KEY, v TEXT NOT NULL, ts REAL NOT NULL);
"""


# ---------------------------------------------------------------- models
class Indicator(BaseModel):
    kind: str
    value: str = Field(min_length=2, max_length=200)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in INDICATOR_KINDS:
            raise ValueError("unknown indicator kind")
        return v


class SessionBody(BaseModel):
    household: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    kind: str = Field(pattern=r"^(call|desktop|browser)$")
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    tags: list[str] = Field(default_factory=list, max_length=60)
    sequence: str = Field(default="", max_length=120, pattern=r"^[A-Z>]*$")
    score: int = Field(ge=0, le=100)
    indicators: list[Indicator] = Field(default_factory=list, max_length=50)
    envelope: Optional[str] = Field(default=None, max_length=int(MAX_ENVELOPE * 1.4))
    envelope_fp: Optional[str] = Field(default=None, max_length=32)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        bad = [t for t in v if t not in attackshape.TAGS]
        if bad:
            raise ValueError(f"unknown tags: {bad[:3]}")
        return sorted(set(v))


class EventsBody(BaseModel):
    """Content-free event stream from a browser extension or phone. The server derives the
    shape; nothing in an event may carry victim content (domains, categories, field *types*,
    installer names and process names only). No envelope: shape-only sessions."""
    household: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    kind: str = Field(pattern=r"^(call|desktop|browser)$")
    events: list[dict] = Field(min_length=1, max_length=2000)
    indicators: list[Indicator] = Field(default_factory=list, max_length=50)
    started_at: Optional[float] = None
    ended_at: Optional[float] = None

    @field_validator("events")
    @classmethod
    def _events(cls, v: list[dict]) -> list[dict]:
        allowed = {"t", "kind", "kind2", "query", "domain", "category", "direction", "name", "parent", "signed",
                   "signer", "tool", "state", "field", "title", "process", "text"}
        out = []
        for e in v:
            if not isinstance(e, dict) or not isinstance(e.get("kind"), str):
                raise ValueError("each event needs a kind")
            clean = {}
            for k in e:
                if k not in allowed:
                    continue
                val = e[k]
                if isinstance(val, str):
                    clean[k] = val[:200]
                elif isinstance(val, (bool, int, float)) or val is None:
                    clean[k] = val
            out.append(clean)
        return out


class PanicBody(BaseModel):
    device: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=200)


class StatusBody(BaseModel):
    status: str = Field(pattern=r"^(open|reported|takedown|ignored)$")
    notes: Optional[str] = Field(default=None, max_length=2000)


class CorpusBody(BaseModel):
    run_id: str = Field(max_length=80)
    metrics: dict
    per_signal: list[dict] = Field(default_factory=list, max_length=200)
    thresholds: dict = Field(default_factory=dict)
    sample_counts: dict = Field(default_factory=dict)


class PatternsBody(BaseModel):
    derived_at: str = Field(max_length=40)
    tag_weights: dict[str, float] = Field(default_factory=dict)
    sequences: list[dict] = Field(default_factory=list, max_length=500)
    notes: str = Field(default="", max_length=2000)


# ---------------------------------------------------------------- store
class IngestStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()

    def add_session(self, b: SessionBody, device_kind: str, blob: bytes | None) -> dict:
        now = time.time()
        household = hashlib.sha256(b.household.encode()).hexdigest()[:24]
        level = attackshape._level(b.score)
        exp = now + RETENTION_DAYS * 86400
        cur = self.conn.execute(
            "INSERT INTO sessions(ts, household, device_kind, kind, started_at, ended_at, tags, sequence, score, level,"
            " envelope, envelope_fp, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now, household, device_kind, b.kind, b.started_at, b.ended_at, json.dumps(b.tags), b.sequence,
             b.score, level, blob, b.envelope_fp, exp))
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        for t in b.tags:
            self.conn.execute("INSERT INTO pattern_daily(day, tag, kind, n) VALUES (?,?,?,1) "
                              "ON CONFLICT(day, tag, kind) DO UPDATE SET n=n+1", (day, t, b.kind))
        if b.sequence:
            self.conn.execute("INSERT INTO sequence_daily(day, sequence, n) VALUES (?,?,1) "
                              "ON CONFLICT(day, sequence) DO UPDATE SET n=n+1", (day, b.sequence))
        self.conn.commit()
        return {"id": cur.lastrowid, "household": household, "retained_until": exp}

    def retention(self) -> dict:
        now = time.time()
        n = self.conn.execute("UPDATE sessions SET envelope=NULL WHERE envelope IS NOT NULL AND expires_at<?", (now,)).rowcount
        m = self.conn.execute("DELETE FROM sessions WHERE expires_at<? AND envelope IS NULL", (now - 30 * 86400,)).rowcount
        self.conn.commit()
        return {"envelopes_dropped": n, "rows_dropped": m}

    def overview(self, days: int = 30) -> dict:
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
        rows = self.conn.execute("SELECT day, tag, SUM(n) FROM pattern_daily WHERE day>=? GROUP BY day, tag", (since,)).fetchall()
        by_day: dict[str, dict[str, int]] = {}
        tag_totals: dict[str, int] = {}
        for day, tag, n in rows:
            by_day.setdefault(day, {})[tag] = n
            tag_totals[tag] = tag_totals.get(tag, 0) + n
        seqs = self.conn.execute("SELECT sequence, SUM(n) s FROM sequence_daily WHERE day>=? GROUP BY sequence ORDER BY s DESC LIMIT 8",
                                 (since,)).fetchall()
        tot = self.conn.execute("SELECT COUNT(*), COUNT(envelope), COALESCE(SUM(LENGTH(envelope)),0), COUNT(DISTINCT household) FROM sessions").fetchone()
        levels = dict(self.conn.execute("SELECT level, COUNT(*) FROM sessions GROUP BY level").fetchall())
        kinds = dict(self.conn.execute("SELECT kind, COUNT(*) FROM sessions GROUP BY kind").fetchall())
        return {"sessions": tot[0], "envelopes_held": tot[1], "envelope_bytes": tot[2], "households": tot[3],
                "levels": levels, "kinds": kinds, "retention_days": RETENTION_DAYS,
                "tags": sorted(({"tag": t, "n": n, "label": attackshape.TAGS[t][1]} for t, n in tag_totals.items()),
                               key=lambda x: -x["n"]),
                "by_day": by_day, "sequences": [{"sequence": s, "n": n} for s, n in seqs]}

    def list_sessions(self, limit: int = 50, days: int = 30) -> list[dict]:
        """Shape only: kind, level, tags, timing. Never the envelope, never the household pseudonym."""
        since = time.time() - days * 86400
        rows = self.conn.execute(
            "SELECT id, ts, device_kind, kind, started_at, ended_at, tags, sequence, score, level,"
            " envelope IS NOT NULL, expires_at FROM sessions WHERE ts>? ORDER BY ts DESC LIMIT ?",
            (since, limit)).fetchall()
        return [{"id": r[0], "ts": r[1], "device_kind": r[2], "kind": r[3], "started_at": r[4], "ended_at": r[5],
                 "tags": json.loads(r[6]), "labels": [attackshape.TAGS[t][1] for t in json.loads(r[6]) if t in attackshape.TAGS],
                 "sequence": r[7], "score": r[8], "level": r[9], "sealed": bool(r[10]), "expires_at": r[11]}
                for r in rows]

    def blob_put(self, k: str, v: dict) -> None:
        self.conn.execute("INSERT INTO admin_blobs(k, v, ts) VALUES (?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, ts=excluded.ts",
                          (k, json.dumps(v), time.time()))
        self.conn.commit()

    def blob_get(self, k: str) -> dict | None:
        r = self.conn.execute("SELECT v, ts FROM admin_blobs WHERE k=?", (k,)).fetchone()
        return {"ts": r[1], **json.loads(r[0])} if r else None

    def export_envelopes(self, out: Path) -> int:
        """CLI only. Writes sealed envelopes as JSONL for scp to the analysis environment."""
        n = 0
        with out.open("w") as f:
            for row in self.conn.execute("SELECT id, ts, household, kind, tags, sequence, score, envelope, envelope_fp "
                                         "FROM sessions WHERE envelope IS NOT NULL"):
                f.write(json.dumps({"id": row[0], "ts": row[1], "household": row[2], "kind": row[3],
                                    "tags": json.loads(row[4]), "sequence": row[5], "score": row[6],
                                    "envelope": base64.b64encode(row[7]).decode(), "envelope_fp": row[8]}) + "\n")
                n += 1
        return n


# ---------------------------------------------------------------- mount
def mount_ingest(app: FastAPI, *, conn: sqlite3.Connection, require_auth: Callable,
                 notify: Optional[Callable[[str, str], Any]] = None, http=None,
                 household_key: str = "") -> dict:
    """household_key: secret used to derive the household pseudonym server-side. One box serves one
    household, so every device linked here reports as the same household; the client-supplied value is
    ignored. That keeps the "two households must report a number" rule honest: two phones in one home
    can never promote a family member's number to an indicator, and a single token cannot fake a
    second household."""
    store = IngestStore(conn)
    clusters = ClusterStore(conn)
    tokens: TokenStore = app.state.addons["tokens"] if getattr(app.state, "addons", None) else TokenStore(conn)
    pubkey = os.environ.get("ANALYSIS_PUBLIC_KEY", "").strip()
    reporter = {"name": os.environ.get("REPORTER_NAME", "Guardian Security Center"),
                "email": os.environ.get("REPORTER_EMAIL", "")}
    notify = notify or (lambda t, m: None)

    require_cert = os.environ.get("INGEST_REQUIRE_CLIENT_CERT", "0").strip().lower() in ("1", "true", "yes")

    async def device(authorization: str | None = Header(default=None),
                     x_client_cert_cn: str | None = Header(default=None)):
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok)
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        # Caddy overwrites this header from the verified client certificate on /api/ingest/*;
        # a client cannot supply it because the app is only reachable through Caddy. When no
        # certificate was presented Caddy leaves the placeholder unexpanded, so the value must look
        # like a distinguished name, not merely be non-empty.
        if require_cert and not _DN.search((x_client_cert_cn or "").strip()):
            raise HTTPException(403, "A device certificate is required for capture uploads")
        return d

    def household_for(d) -> str:
        key = (household_key or os.environ.get("SESSION_SECRET") or "guardian").encode()
        return "hh_" + hashlib.blake2b(b"household:box", key=key[:64], digest_size=15).hexdigest()

    _DN = re.compile(r"(^|,)\s*CN=")

    _REMOTE = {"remote_tool_installed", "remote_session_active", "remote_tool_unsigned", "remote_spawned_by_browser"}

    def _remote_alert(d, tags, score: int) -> None:
        """Only the fact and the device name: no site, no tool path."""
        circle = getattr(app.state, "circle", None)
        if circle is None or score < 50 or not (_REMOTE & set(tags)) or getattr(d, "id", None) is None:
            return
        circle.add_request(d, "other", "Remote-control software started on this computer during a session that looks like a scam. "
                           "Call them and ask who they are letting in.", score, alert=True)

    def _panic(device_name: str, note: str = "") -> dict:
        """The help button. Alerts the trusted contact naming only the device, and hands back the
        four things to do right now. Nothing about the site or call is included in the push."""
        clusters.audit(device_name, "panic", "help button pressed")
        notify("Help button pressed", f"Someone on '{device_name}' pressed the Security Center help button. Call them now.")
        return {"ok": True, "steps": PANIC_STEPS, "contact_notified": True}

    ing = APIRouter(prefix="/api/ingest", tags=["ingest"])

    @ing.get("/pubkey")
    def get_pubkey(d=Depends(device)):
        if not pubkey:
            return {"public_key": None, "fingerprint": None, "note": "ANALYSIS_PUBLIC_KEY not set; envelopes will be refused"}
        return {"public_key": pubkey, "fingerprint": sealed.fingerprint(pubkey)}

    @ing.get("/tags")
    def get_tags(d=Depends(device)):
        return {"tags": attackshape.TAGS, "kinds": list(INDICATOR_KINDS)}

    @ing.post("/session")
    def post_session(body: SessionBody, d=Depends(device)):
        body.household = household_for(d)
        blob: bytes | None = None
        if body.envelope:
            if not pubkey:
                raise HTTPException(503, "Server has no analysis key; send tags only")
            try:
                blob = base64.b64decode(body.envelope, validate=True)
            except Exception:
                raise HTTPException(400, "envelope must be base64")
            if len(blob) > MAX_ENVELOPE or not sealed.is_envelope(blob):
                raise HTTPException(400, "not a sealed envelope")
            if body.envelope_fp and body.envelope_fp != sealed.fingerprint(pubkey):
                raise HTTPException(409, "envelope sealed to a different key; refresh /api/ingest/pubkey")
        ind = [{"kind": i.kind, "value": i.value} for i in body.indicators if normalize(i.kind, i.value)]
        rec = store.add_session(body, getattr(d, "kind", "device"), blob)
        if ind:
            clusters.add_observation(body.household, ind, time.time())
            clusters.rebuild()
        _remote_alert(d, body.tags, body.score)
        if body.score >= 75:
            notify("Scam session recorded", f"A {body.kind} session on '{getattr(d, 'name', 'a device')}' scored {body.score}.")
        return {"ok": True, "session_id": rec["id"], "retained_until": rec["retained_until"],
                "cluster": clusters.predict(ind) if ind else None}

    @ing.post("/events")
    def post_events(body: EventsBody, d=Depends(device)):
        """Browser / phone path: events in, shape out. The events are content-free by contract and
        the redactor still runs over any free-text keys before analysis, as a second fence."""
        from .redact import redact_event
        events = [redact_event(e) for e in body.events]
        shape = attackshape.analyze_session(events)
        sb = SessionBody(household=household_for(d), kind=body.kind, started_at=body.started_at,
                         ended_at=body.ended_at, tags=sorted(shape.tags), sequence=shape.sequence[:120],
                         score=shape.score, indicators=body.indicators)
        ind = [{"kind": i.kind, "value": i.value} for i in body.indicators if normalize(i.kind, i.value)]
        rec = store.add_session(sb, getattr(d, "kind", "device"), None)
        if ind:
            clusters.add_observation(body.household, ind, time.time())
            clusters.rebuild()
        _remote_alert(d, shape.tags, shape.score)
        if shape.score >= 75:
            notify("Scam session recorded", f"A {body.kind} session on '{getattr(d, 'name', 'a device')}' scored {shape.score}.")
        return {"ok": True, "session_id": rec["id"], "shape": shape.to_dict(),
                "cluster": clusters.predict(ind) if ind else None}

    @ing.post("/panic")
    def device_panic(body: PanicBody, d=Depends(device)):
        """'I think I'm being scammed' from a linked phone or extension."""
        return _panic(body.device or getattr(d, "name", "a device"), body.note)

    @ing.post("/retention", dependencies=[Depends(require_auth)])
    def run_retention():
        r = store.retention()
        r["orphan_indicators_purged"] = clusters.purge_orphans()
        return r

    app.include_router(ing)

    @app.post("/api/panic", dependencies=[Depends(require_auth)])
    def household_panic(body: PanicBody):
        return _panic(body.device or "the household dashboard", body.note)

    # ------------------------------------------------ dashboard
    center = APIRouter(prefix="/api/center", tags=["center"], dependencies=[Depends(require_auth)])

    @center.get("/overview")
    def overview():
        ov = store.overview()
        cl = clusters.list_clusters()
        ov["clusters"] = {"total": len(cl), "open": sum(c["status"] == "open" for c in cl),
                          "reported": sum(c["status"] == "reported" for c in cl),
                          "takedown": sum(c["status"] == "takedown" for c in cl), "recent": cl[:5]}
        ov["corpus"] = store.blob_get("corpus")
        ov["patterns"] = store.blob_get("patterns")
        ov["analysis_key"] = sealed.fingerprint(pubkey) if pubkey else None
        ov["devices"] = len(tokens.list())
        return ov

    @center.get("/sessions")
    def sessions(limit: int = Query(default=50, le=200), days: int = Query(default=30, le=365)):
        return {"sessions": store.list_sessions(limit, days)}

    @center.get("/signals")
    async def signal_breakdown(url: str = Query(min_length=3, max_length=2048), online: bool = True):
        return await signals.assess_url(http, url, online=online and http is not None)

    app.include_router(center)

    cl = APIRouter(prefix="/api/clusters", tags=["clusters"], dependencies=[Depends(require_auth)])

    @cl.get("")
    def list_clusters(status: str | None = None):
        return {"clusters": clusters.list_clusters(status)}

    @cl.post("/rebuild")
    def rebuild():
        return {"clusters": clusters.rebuild()}

    @cl.get("/{cluster_id}")
    def get_cluster(cluster_id: int):
        c = clusters.cluster(cluster_id)
        if not c:
            raise HTTPException(404, "No such cluster")
        return c

    @cl.get("/{cluster_id}/report")
    def cluster_report(cluster_id: int, format: str = Query(default="ic3", pattern=r"^(ic3|apwg|abuse)$")):
        rep = clusters.report(cluster_id, format, reporter)
        if rep is None:
            raise HTTPException(404, "No such cluster")
        if isinstance(rep, str):
            return PlainTextResponse(rep)
        return rep

    @cl.post("/{cluster_id}/status")
    def cluster_status(cluster_id: int, body: StatusBody):
        if not clusters.cluster(cluster_id):
            raise HTTPException(404, "No such cluster")
        clusters.set_status(cluster_id, body.status, body.notes)
        clusters.audit("dashboard", "status_" + body.status, str(cluster_id))
        return {"ok": True}

    app.include_router(cl)

    adm = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_auth)])

    @adm.post("/corpus")
    def put_corpus(body: CorpusBody):
        store.blob_put("corpus", body.model_dump())
        return {"ok": True}

    @adm.get("/corpus")
    def get_corpus():
        return store.blob_get("corpus") or {}

    @adm.post("/patterns")
    def put_patterns(body: PatternsBody):
        store.blob_put("patterns", body.model_dump())
        return {"ok": True}

    @adm.get("/patterns")
    def get_patterns():
        return store.blob_get("patterns") or {}

    app.include_router(adm)

    @app.get("/api/audit", dependencies=[Depends(require_auth)])
    def audit(limit: int = 100):
        rows = conn.execute("SELECT ts, actor, action, target FROM audit ORDER BY ts DESC LIMIT ?", (min(limit, 500),)).fetchall()
        return {"audit": [{"ts": r[0], "actor": r[1], "action": r[2], "target": r[3]} for r in rows]}

    @app.get("/center")
    def center_page():
        return FileResponse(STATIC / "center.html")

    async def _retention_loop():
        while True:
            await asyncio.sleep(6 * 3600)
            try:
                store.retention()
                clusters.purge_orphans()
            except Exception as exc:   # pragma: no cover
                log.warning("retention failed: %s", exc)

    @app.on_event("startup")
    async def _start():
        try:
            asyncio.get_running_loop().create_task(_retention_loop())
        except RuntimeError:   # pragma: no cover
            pass

    return {"ingest": store, "clusters": clusters}


# ---------------------------------------------------------------- CLI
def _cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="guardian-ingest", description="Ingest maintenance (run on the box over SSH)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="write sealed envelopes to JSONL for the analysis environment")
    e.add_argument("--db", default=os.environ.get("GUARDIAN_DB", "data/guardian.sqlite3"))
    e.add_argument("--out", required=True)
    r = sub.add_parser("retention", help="drop expired envelopes now")
    r.add_argument("--db", default=os.environ.get("GUARDIAN_DB", "data/guardian.sqlite3"))
    a = ap.parse_args(argv)
    conn = sqlite3.connect(a.db)
    store = IngestStore(conn)
    if a.cmd == "export":
        n = store.export_envelopes(Path(a.out))
        ClusterStore(conn).audit("cli", "export_envelopes", f"{n} -> {a.out}")
        print(f"wrote {n} sealed envelopes to {a.out}")
    else:
        print(store.retention())
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
