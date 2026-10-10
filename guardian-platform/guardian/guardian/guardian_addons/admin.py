"""Admin panel: train and manage the databases behind detection.

Every route needs the dashboard session (the admin password or an owner account). Mounted from
guardian_addons.integrate.install, page at /admin.

Databases managed here
    lists       DATA_DIR/feeds/custom_block.txt, custom_allow.txt         (feed layer, instant)
                corpus/data/legit_extra.txt, phish_extra.txt              (harness regression sets)
    verdicts    the verdict cache: what the pipeline decided, recheck / forget / label
    callers     caller-reputation overrides (numbers are hashed with CALLER_SALT before storage)
    shadow      would-be blocks awaiting a "fine" / "correct" label (the false-positive counter)
    corpus      accuracy runs from `python -m corpus`, launched here as background jobs
    patterns    tag weights derived in the analysis environment
    ai          which OpenAI-compatible node the judge uses (this PC's Ollama, the Pi 5 router, ...)
    peers       other Guardian nodes that exchange knowledge (lists, deep verdicts, indicators)
    sentinel    the desktop agent on this machine (~/.guardian-agent)

Routes
    GET  /admin
    GET  /api/admin/status
    GET  /api/admin/lists/{name}          POST {add:[], remove:[]}
    POST /api/admin/feeds/refresh
    GET  /api/admin/verdicts?q=&limit=    DELETE /api/admin/verdicts/{host}
    POST /api/admin/verdicts/recheck      {host}
    POST /api/admin/verdicts/label        {host, label: bad|good}
    GET  /api/admin/callers               POST /api/admin/callers/override {number, category, note}
    DELETE /api/admin/callers/override/{nhash}
    GET  /api/admin/jobs                  POST {kind, ...}   GET /api/admin/jobs/{id}   POST /api/admin/jobs/{id}/cancel
    GET  /api/admin/runs                  GET /api/admin/runs/{run}
    GET  /api/admin/ai                    POST {node}  or {provider, base_url, model, api_key}
    POST /api/admin/ai/test               {url}
    GET  /api/admin/peers                 POST {name, url, token}   DELETE /{id}   POST /{id}/sync
    POST /api/admin/peers/tokens          {name} -> a token another node uses to pull from this one
    GET  /api/admin/export                (dashboard session OR a peer bearer token)
    POST /api/admin/import                {export}
    GET  /api/admin/sentinel
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .callers import CATEGORIES as CALLER_CATEGORIES

log = logging.getLogger("guardian.admin")

STATIC = Path(__file__).resolve().parents[1] / "static"
ROOT = Path(__file__).resolve().parents[3]            # guardian-platform/
CORPUS_DATA = ROOT / "corpus" / "data"
CORPUS_RUNS = ROOT / "corpus" / "runs"

LISTS = {
    "block": ("feeds", "custom_block.txt", "domain"),
    "allow": ("feeds", "custom_allow.txt", "domain"),
    "legit_extra": ("corpus", "legit_extra.txt", "url"),
    "phish_extra": ("corpus", "phish_extra.txt", "url"),
}
LIST_HEADERS = {
    "block": "custom block list - one domain per line",
    "allow": "custom allow list - one domain per line",
    "legit_extra": "Sites the target users actually visit. Add your own bank, credit union, utility, pharmacy.",
    "phish_extra": "Hand-written examples of the shapes you expect. Real feeds replace these; keep for regression.",
}
_RUN_ID = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
_HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z0-9\-]{2,63}$")
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
JOB_LOG_LINES = 400
MAX_JOBS = 40
# How often every node pulls from its peers. Redundant nodes want minutes, not hours:
# PEER_SYNC_MINUTES wins over the older PEER_SYNC_HOURS; 0 turns the automatic sync off.
PEER_SYNC_HOURS = (float(os.environ["PEER_SYNC_MINUTES"]) / 60 if os.environ.get("PEER_SYNC_MINUTES")
                   else float(os.environ.get("PEER_SYNC_HOURS", "0.05") or 0))
FEED_NAMES = ("phishtank", "openphish", "urlhaus", "tranco")

# Built-in AI nodes: any OpenAI-compatible server. Base URLs and models can be changed from the page.
DEFAULT_NODES = {
    "this-pc": {"label": "This PC (Ollama)", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5-coder:14b"},
    "pi5": {"label": "Pi 5 (deckrouter)", "base_url": "http://deckhub:8100/v1", "model": "local"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS peers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    token TEXT NOT NULL,                -- what WE present to THEM
    created_at REAL NOT NULL,
    last_sync REAL, last_result TEXT
);
CREATE TABLE IF NOT EXISTS peer_tokens (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen REAL,
    revoked INTEGER NOT NULL DEFAULT 0
);
"""


# ---------------------------------------------------------------- models
class ListEdit(BaseModel):
    add: list[str] = Field(default_factory=list, max_length=500)
    remove: list[str] = Field(default_factory=list, max_length=500)


class HostBody(BaseModel):
    host: str = Field(min_length=3, max_length=253)


class LabelBody(HostBody):
    label: str = Field(pattern=r"^(bad|good)$")


class CallerOverrideBody(BaseModel):
    number: str = Field(min_length=3, max_length=32)
    category: str
    note: Optional[str] = Field(default=None, max_length=200)


class JobBody(BaseModel):
    kind: str = Field(pattern=r"^(pull|score|report|diff)$")
    run: Optional[str] = Field(default=None, max_length=40)
    old: Optional[str] = Field(default=None, max_length=40)
    mode: str = Field(default="offline", pattern=r"^(offline|enriched|full)$")
    pos: Optional[int] = Field(default=None, ge=1, le=200_000)
    neg: Optional[int] = Field(default=None, ge=1, le=1_000_000)
    threshold: int = Field(default=70, ge=1, le=100)
    feeds: list[str] = Field(default_factory=list, max_length=6)


class AIBody(BaseModel):
    node: Optional[str] = Field(default=None, max_length=40)
    provider: Optional[str] = Field(default=None, pattern=r"^(none|openai|anthropic)$")
    base_url: Optional[str] = Field(default=None, max_length=300)
    model: Optional[str] = Field(default=None, max_length=120)
    api_key: Optional[str] = Field(default=None, max_length=300)


class URLBody(BaseModel):
    url: str = Field(min_length=3, max_length=2048)


class PeerBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=8, max_length=300)
    token: str = Field(min_length=8, max_length=200)


class PeerTokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class ImportBody(BaseModel):
    export: dict
    source: str = Field(default="import", max_length=60)


# ---------------------------------------------------------------- jobs
class Job:
    def __init__(self, id: int, kind: str, args: list[str]):
        self.id, self.kind, self.args = id, kind, args
        self.started = time.time()
        self.finished: float | None = None
        self.code: int | None = None
        self.lines: deque[str] = deque(maxlen=JOB_LOG_LINES)
        self.proc: subprocess.Popen | None = None

    def to_dict(self, with_log: bool = False) -> dict:
        d = {"id": self.id, "kind": self.kind, "args": self.args, "started": self.started, "finished": self.finished,
             "code": self.code, "running": self.finished is None, "tail": list(self.lines)[-3:]}
        if with_log:
            d["log"] = list(self.lines)
        return d


class JobRunner:
    """Runs `python -m corpus ...` in the platform root, one at a time, keeping the log in memory."""

    def __init__(self, root: Path):
        self.root = root
        self.jobs: dict[int, Job] = {}
        self.lock = threading.Lock()
        self._next = 1

    @staticmethod
    def build_args(b: JobBody) -> list[str]:
        if b.kind == "pull":
            args = ["pull"]
            if b.feeds:
                bad = [f for f in b.feeds if f not in FEED_NAMES]
                if bad:
                    raise ValueError(f"unknown feed {bad[0]}")
                args += ["--feeds", *b.feeds]
            return args
        if not b.run or not _RUN_ID.match(b.run):
            raise ValueError("run id: letters, digits, - and _ only")
        if b.kind == "score":
            args = ["score", "--mode", b.mode, "--run", b.run, "--threshold", str(b.threshold)]
            if b.pos:
                args += ["--pos", str(b.pos)]
            if b.neg:
                args += ["--neg", str(b.neg)]
            return args
        if b.kind == "report":
            return ["report", "--run", b.run, "--threshold", str(b.threshold)]
        if not b.old or not _RUN_ID.match(b.old):
            raise ValueError("old run id: letters, digits, - and _ only")
        return ["diff", "--old", b.old, "--new", b.run, "--threshold", str(b.threshold)]

    def start(self, b: JobBody) -> Job:
        args = self.build_args(b)
        with self.lock:
            if any(j.finished is None for j in self.jobs.values()):
                raise RuntimeError("a job is already running; wait for it to finish")
            job = Job(self._next, b.kind, args)
            self._next += 1
            self.jobs[job.id] = job
            for old in sorted(self.jobs)[:-MAX_JOBS]:
                self.jobs.pop(old, None)
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            job.proc = subprocess.Popen([sys.executable, "-m", "corpus", *args], cwd=str(self.root), env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                        encoding="utf-8", errors="replace")
        except OSError as exc:
            job.finished, job.code = time.time(), -1
            job.lines.append(f"could not start: {exc}")
            return job
        threading.Thread(target=self._pump, args=(job,), daemon=True).start()
        return job

    def _pump(self, job: Job) -> None:
        assert job.proc and job.proc.stdout
        for raw in job.proc.stdout:
            for part in raw.replace("\r", "\n").split("\n"):
                if part.strip():
                    job.lines.append(part.rstrip()[:400])
        job.code = job.proc.wait()
        job.finished = time.time()

    def cancel(self, job_id: int) -> bool:
        job = self.jobs.get(job_id)
        if not job or job.finished is not None or not job.proc:
            return False
        job.proc.kill()
        return True

    def list(self) -> list[dict]:
        return [j.to_dict() for j in sorted(self.jobs.values(), key=lambda j: -j.id)]


# ---------------------------------------------------------------- helpers
def _read_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [l.strip() for l in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if l.strip() and not l.strip().startswith("#")]


def _write_list(path: Path, entries: list[str], header: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(sorted(set(entries)))
    path.write_text(f"# {header}\n{body}\n" if body else f"# {header}\n", encoding="utf-8")


def _clean_domain(raw: str) -> str | None:
    from .. import domains
    host = domains.normalize(raw.strip().split("://")[-1].split("/")[0].split(":")[0])
    return host if host and _HOST.match(host) and not domains.is_ip(host) else None


def _clean_url(raw: str) -> str | None:
    v = raw.strip()
    if not v or len(v) > 2048 or any(c.isspace() for c in v):
        return None
    if "://" not in v:
        v = "https://" + v
    host = v.split("://", 1)[1].split("/")[0].split(":")[0].lower()
    return v if _HOST.match(host) or re.match(r"^\d{1,3}(\.\d{1,3}){3}$", host) else None


def _hash_token(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def _sentinel_status() -> dict:
    home = Path.home() / ".guardian-agent"
    out: dict[str, Any] = {"installed": home.exists(), "home": str(home)}
    cfg = home / "config.json"
    if cfg.exists():
        try:
            c = json.loads(cfg.read_text())
            out.update({"server": c.get("server"), "mode": c.get("mode"), "linked": bool(c.get("token")),
                        "capture_pixels": c.get("capture_pixels"), "analysis_key": c.get("analysis_key_fp") or None,
                        "listen_port": c.get("listen_port")})
        except ValueError:
            out["error"] = "config.json unreadable"
    base = home / "baseline.json"
    if base.exists():
        try:
            b = json.loads(base.read_text())
            out["baseline"] = {"started": b.get("started"), "programs": len(b.get("programs", {}) or {}),
                               "sites": len(b.get("sites", {}) or {}), "learn_days": b.get("learn_days")}
        except ValueError:
            pass
    log_path = home / "sessions.log"
    if log_path.exists():
        sessions = []
        for l in log_path.read_text(errors="replace").splitlines()[-10:]:
            try:
                d = json.loads(l)
            except ValueError:
                continue
            sessions.append({"ts": d.get("ts"), "score": d.get("score"), "sequence": d.get("sequence"),
                             "tags": (d.get("tags") or [])[:6], "mode": d.get("mode")})
        out["sessions"] = sessions
    spool = home / "spool"
    out["spooled"] = len(list(spool.glob("*.json"))) if spool.exists() else 0
    slog = home / "sentinel.log"
    out["log_mtime"] = slog.stat().st_mtime if slog.exists() else None
    return out


# ---------------------------------------------------------------- mount
def mount_admin(app: FastAPI, ctx, require_auth: Callable) -> dict:
    s = ctx.settings
    db = ctx.db
    conn = db.conn_shared                      # the lock-serialized connection (see guardian.db.LockedConnection)
    conn.executescript(SCHEMA)
    conn.commit()
    runner = JobRunner(ROOT)
    feeds_dir = Path(s.data_dir) / "feeds"
    addons = getattr(app.state, "addons", None) or {}
    callers = addons.get("callers")
    tokens = addons.get("tokens")

    # ---- AI node config, persisted in kv and applied to the live settings object
    nodes = {k: dict(v) for k, v in DEFAULT_NODES.items()}
    try:
        for k, v in json.loads(db.kv_get("admin:ai_nodes") or "{}").items():
            if k in nodes and isinstance(v, dict):
                nodes[k].update({x: str(v[x])[:300] for x in ("base_url", "model") if x in v})
    except ValueError:
        pass
    ai_state = {"node": db.kv_get("admin:ai_node") or ""}

    def apply_ai(cfg: dict) -> None:
        s.llm_provider = cfg.get("provider") or s.llm_provider
        s.llm_base_url = (cfg.get("base_url") or s.llm_base_url).rstrip("/")
        s.llm_model = cfg.get("model") if cfg.get("model") is not None else s.llm_model
        if cfg.get("api_key"):
            s.llm_api_key = cfg["api_key"]
        ctx.detector._mem.clear()
        db.run("DELETE FROM verdicts WHERE source='deep'")

    try:
        saved_ai = json.loads(db.kv_get("admin:ai") or "null")
        if saved_ai:
            key = db.kv_get("admin:ai_key")
            if key:
                saved_ai["api_key"] = key
            apply_ai(saved_ai)
            log.info("AI judge from admin panel: %s / %s", s.llm_provider, s.llm_model)
    except ValueError:
        pass

    async def probe_node(client: httpx.AsyncClient, base_url: str) -> dict:
        try:
            r = await client.get(base_url.rstrip("/") + "/models", timeout=4)
            if r.status_code != 200:
                return {"alive": False, "detail": f"HTTP {r.status_code}"}
            data = r.json().get("data", [])
            return {"alive": True, "models": [str(m.get("id"))[:80] for m in data if isinstance(m, dict)][:40]}
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            return {"alive": False, "detail": type(exc).__name__}

    def active_ai() -> dict:
        return {"provider": s.llm_provider, "base_url": s.llm_base_url, "model": s.llm_model,
                "enabled": ctx.detector.judge.enabled, "node": ai_state["node"] or None}

    async def ai_view() -> dict:
        http = getattr(ctx.detector, "api_client", None)
        out = {"active": active_ai(), "nodes": {}}
        for k, n in nodes.items():
            probe = await probe_node(http, n["base_url"]) if http is not None else {"alive": None}
            out["nodes"][k] = {**n, **probe}
        return out

    # ---- peer auth: dashboard session OR a peer bearer token
    def peer_token_ok(authorization: str | None) -> str | None:
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        if not tok or not tok.startswith("gp_"):
            return None
        row = conn.execute("SELECT id, name FROM peer_tokens WHERE token_hash=? AND revoked=0", (_hash_token(tok),)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE peer_tokens SET last_seen=? WHERE id=?", (time.time(), row[0]))
        conn.commit()
        return row[1]

    async def session_or_peer(request: Request, authorization: str | None = Header(default=None)) -> str:
        name = peer_token_ok(authorization)
        if name:
            return f"peer:{name}"
        try:
            require_auth(request)
        except HTTPException:
            raise HTTPException(401, "Sign in, or present a peer token")
        return "dashboard"

    from .appupdate import mount_appupdate
    releases = mount_appupdate(app, conn=conn, data_dir=Path(s.data_dir), require_auth=require_auth, session_or_peer=session_or_peer)

    from .intel import mount_intel
    from .tactics import mount_tactics
    intel = mount_intel(app, conn=conn, settings=s, feeds=ctx.feeds, detector=ctx.detector, callers=callers, db=db,
                        require_auth=require_auth)
    tactics = mount_tactics(app, conn=conn, settings=s, require_auth=require_auth, tokens=tokens)
    from .watch import mount_watch
    watch = mount_watch(app, conn=conn, settings=s, db=db, require_auth=require_auth, tokens=tokens)
    tactics.watch = watch

    circle = getattr(app.state, "circle", None)
    corrections = getattr(app.state, "corrections", None)
    from .replication import Replicator
    node_name = os.environ.get("GUARDIAN_NODE_NAME", "guardian")
    repl = Replicator(conn, node_name, {
        name: ((feeds_dir / fname) if where == "feeds" else (CORPUS_DATA / fname), LIST_HEADERS[name],
               _clean_domain if kind == "domain" else _clean_url)
        for name, (where, fname, kind) in LISTS.items()}, _read_list, _write_list)

    # ---- knowledge export / import
    def export_knowledge() -> dict:
        now = time.time()
        verdicts = db.rows("SELECT host, score, category, reasons, source, expires_at FROM verdicts "
                           "WHERE expires_at>? AND source IN ('deep','override') ORDER BY expires_at DESC LIMIT 5000", (now,))
        for v in verdicts:
            v["reasons"] = json.loads(v["reasons"])
        caller_rows = conn.execute("SELECT nhash, category, note, created_at FROM caller_overrides").fetchall() if callers else []
        inds = conn.execute("SELECT kind, value, first_seen, last_seen, hits, sources FROM indicators "
                            "ORDER BY last_seen DESC LIMIT 5000").fetchall()
        return {
            "v": 1, "exported_at": now, "node": os.environ.get("GUARDIAN_NODE_NAME", "guardian"),
            "block": _read_list(feeds_dir / "custom_block.txt"),
            "allow": _read_list(feeds_dir / "custom_allow.txt"),
            "verdicts": verdicts,
            "caller_overrides": [{"nhash": r[0], "category": r[1], "note": r[2], "created_at": r[3]} for r in caller_rows],
            "caller_salt_fp": hashlib.sha256((callers.salt if callers else "").encode()).hexdigest()[:12],
            "indicators": [{"kind": r[0], "value": r[1], "first_seen": r[2], "last_seen": r[3], "hits": r[4],
                            "sources": json.loads(r[5])} for r in inds],
            "app_releases": releases.export_meta(),
            "tactic_patterns": tactics.export(),
            "circle": circle.export() if circle is not None else {},
            "corrections": corrections.export() if corrections is not None else {},
            "categories": app.state.categories.export() if getattr(app.state, "categories", None) is not None else [],
            **repl.export(),
        }

    def import_knowledge(exp: dict, source: str) -> dict:
        res: dict[str, Any] = {"block": 0, "allow": 0, "verdicts": 0, "caller_overrides": 0, "indicators": 0, "skipped": []}
        if exp.get("v") != 1:
            raise ValueError("unknown export version")
        salt_ok = bool(callers) and exp.get("caller_salt_fp") == hashlib.sha256(callers.salt.encode()).hexdigest()[:12]
        rep = repl.import_(exp, salt_ok)
        rep["tactic_patterns"] = tactics.import_(exp.get("tactic_patterns") or [])
        if circle is not None:                      # after the device tokens above, so roles find their phones
            rep["circle"] = circle.import_(exp.get("circle"))
        if corrections is not None:
            rep["corrections"] = corrections.import_(exp.get("corrections"))
        if getattr(app.state, "categories", None) is not None:
            rep["categories"] = app.state.categories.import_(exp.get("categories"))
        res["skipped"] += rep.pop("skipped", [])
        res["replicated"] = rep
        if rep.get("lists_changed"):
            res["block"] += int("block" in rep["lists_changed"])
            res["allow"] += int("allow" in rep["lists_changed"])
        for name in (() if exp.get("replication") == 1 else ("block", "allow")):   # older peers: additive merge
            path = feeds_dir / f"custom_{name}.txt"
            have = set(_read_list(path))
            new = {d for d in (_clean_domain(str(x)) for x in (exp.get(name) or [])[:5000]) if d} - have
            if new:
                _write_list(path, sorted(have | new), LIST_HEADERS[name])
                res[name] = len(new)
        now = time.time()
        for v in (exp.get("verdicts") or [])[:5000]:
            if not isinstance(v, dict):
                continue
            host = _clean_domain(str(v.get("host", "")))
            try:
                score, exp_at = int(v.get("score", 0)), float(v.get("expires_at", 0))
            except (TypeError, ValueError):
                continue
            if not host or exp_at <= now or not 0 <= score <= 100:
                continue
            local = db.verdict_get(host)
            if local and (local["source"] == "override" or local["expires_at"] >= exp_at):
                continue
            reasons = [str(r)[:200] for r in (v.get("reasons") or [])][:8]
            cat = v.get("category")
            db.verdict_put(host, score, str(cat)[:40] if cat else None, reasons + [f"Shared by {source}"],
                           "peer", min(exp_at - now, 30 * 86400))
            ctx.detector._mem.pop(host, None)
            res["verdicts"] += 1
        if callers and exp.get("caller_overrides"):
            my_fp = hashlib.sha256(callers.salt.encode()).hexdigest()[:12]
            if exp.get("caller_salt_fp") != my_fp:
                res["skipped"].append("caller overrides: CALLER_SALT differs, hashes would not match")
            else:
                for o in exp["caller_overrides"][:5000]:
                    if not isinstance(o, dict):
                        continue
                    nh, cat = str(o.get("nhash", "")), o.get("category")
                    if not _HEX64.match(nh) or cat not in CALLER_CATEGORIES:
                        continue
                    conn.execute("INSERT OR IGNORE INTO caller_overrides(nhash, category, note, created_at) VALUES (?,?,?,?)",
                                 (nh, cat, (str(o.get("note") or "")[:200]) or f"Shared by {source}", int(now)))
                    res["caller_overrides"] += 1
                conn.commit()
        clusters = getattr(app.state, "clusters", None)
        if clusters is not None:
            for ind in (exp.get("indicators") or [])[:5000]:
                if not isinstance(ind, dict):
                    continue
                kind, value, srcs = ind.get("kind"), str(ind.get("value", "")), ind.get("sources") or []
                if not isinstance(srcs, list) or not srcs:
                    continue
                try:
                    seen = float(ind.get("last_seen") or now)
                except (TypeError, ValueError):
                    seen = now
                # every remote source stays a distinct, prefixed source here: the two-household rule for
                # phone/email indicators still holds across nodes, so a victim's own number never clusters
                for src in srcs[:20]:
                    clusters.add_observation(f"{source}:{src}", [{"kind": kind, "value": value}], seen)
                res["indicators"] += 1
            if res["indicators"]:
                clusters.rebuild()
        if res["block"] or res["allow"]:
            ctx.feeds.load_local()
            ctx.detector.feeds_changed()
        return res

    # ================================================================ routes
    adm = APIRouter(prefix="/api/admin", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    @adm.get("/status")
    async def status():
        f = ctx.feeds
        now = time.time()
        verdicts = db.row("SELECT COUNT(*) n, SUM(source='deep') deep, SUM(source='peer') peer, SUM(score>=?) hot "
                          "FROM verdicts WHERE expires_at>?", (s.block_threshold, now)) or {}
        events = db.row("SELECT COUNT(*) n, SUM(status='pending') pending, SUM(status='approved') approved, "
                        "SUM(status='denied') denied FROM events") or {}
        shadow = getattr(app.state, "shadow", None)
        ingest = getattr(app.state, "ingest", None)
        clusters = getattr(app.state, "clusters", None)
        caller_n = conn.execute("SELECT COUNT(*) FROM caller_overrides").fetchone()[0] if callers else 0
        caller_reports = conn.execute("SELECT COUNT(*) FROM caller_reports").fetchone()[0] if callers else 0
        runs = sorted(CORPUS_RUNS.glob("*.report.json"), key=lambda p: p.stat().st_mtime) if CORPUS_RUNS.exists() else []
        latest = None
        if runs:
            try:
                r = json.loads(runs[-1].read_text())
                latest = {"run_id": r.get("run_id"), "generated": r.get("generated"), "metrics": r.get("metrics")}
            except ValueError:
                pass
        peers = conn.execute("SELECT id, name, url, last_sync, last_result FROM peers ORDER BY id").fetchall()
        return {
            "feeds": {"known_bad": len(f.bad_hosts), "popular": len(f.popular),
                      "custom_block": len(_read_list(feeds_dir / "custom_block.txt")),
                      "custom_allow": len(f.custom_allow), "updated_at": f.updated_at, "offline": s.offline},
            "verdicts": {"cached": verdicts.get("n") or 0, "deep": verdicts.get("deep") or 0,
                         "from_peers": verdicts.get("peer") or 0, "above_block": verdicts.get("hot") or 0},
            "events": {"total": events.get("n") or 0, "pending": events.get("pending") or 0,
                       "approved": events.get("approved") or 0, "denied": events.get("denied") or 0},
            "overrides": len(db.list_overrides()),
            "callers": {"overrides": caller_n, "reports": caller_reports},
            "shadow": shadow.summary() if shadow is not None else None,
            "sessions": ingest.overview(30) if ingest is not None else None,
            "clusters": {"total": len(clusters.list_clusters())} if clusters is not None else None,
            "corpus": {"latest_run": latest, "runs": len(runs), "uploaded": ingest.blob_get("corpus") if ingest else None,
                       "legit_extra": len(_read_list(CORPUS_DATA / "legit_extra.txt")),
                       "phish_extra": len(_read_list(CORPUS_DATA / "phish_extra.txt"))},
            "patterns": ingest.blob_get("patterns") if ingest is not None else None,
            "thresholds": {"block": s.block_threshold, "strict": s.strict_threshold, "deep": s.deep_check_threshold},
            "ai": active_ai(),
            "jobs": runner.list()[:5],
            "peers": [{"id": p[0], "name": p[1], "url": p[2], "last_sync": p[3], "last_result": p[4]} for p in peers],
            "devices": [t.__dict__ for t in tokens.list()] if tokens else [],
            "sentinel": _sentinel_status(),
            "node": os.environ.get("GUARDIAN_NODE_NAME", "guardian"),
            "app": {"latest": releases.latest("arm64-v8a"), "releases": len(releases.list())},
            "testing_phase": bool(getattr(s, "testing_phase", False)),   # [TESTING-PHASE] shown as a banner
            "sync_minutes": round(PEER_SYNC_HOURS * 60, 1),
            "intel": intel.counts(),
            "watch": {"items": conn.execute("SELECT COUNT(*) FROM watch_items").fetchone()[0],
                      "this_week": conn.execute("SELECT COUNT(*) FROM watch_items WHERE published>?", (time.time() - 7 * 86400,)).fetchone()[0]},
            "tactics": dict(conn.execute("SELECT status, COUNT(*) FROM tactic_patterns GROUP BY status").fetchall()),
        }

    # ---- lists
    def _list_path(name: str) -> tuple[Path, str]:
        if name not in LISTS:
            raise HTTPException(404, "No such list")
        where, fname, kind = LISTS[name]
        return (feeds_dir / fname if where == "feeds" else CORPUS_DATA / fname), kind

    @adm.get("/lists/{name}")
    def get_list(name: str):
        path, kind = _list_path(name)
        return {"name": name, "kind": kind, "entries": _read_list(path)}

    @adm.post("/lists/{name}")
    def edit_list(name: str, body: ListEdit):
        path, kind = _list_path(name)
        clean = _clean_domain if kind == "domain" else _clean_url
        have = set(_read_list(path))
        rejected = [x for x in body.add if not clean(x)]
        add = {c for c in (clean(x) for x in body.add) if c}
        remove = {c for c in (clean(x) for x in body.remove) if c} | set(body.remove)
        new = (have | add) - remove
        _write_list(path, sorted(new), LIST_HEADERS[name])
        if name in ("block", "allow"):
            ctx.feeds.load_local()
            ctx.detector.feeds_changed()
        return {"ok": True, "entries": sorted(new), "added": sorted(add - have), "removed": sorted(have & remove),
                "rejected": rejected}

    @adm.post("/feeds/refresh")
    async def feeds_refresh():
        if s.offline:
            raise HTTPException(400, "OFFLINE=1: feeds are not downloaded on this node")
        await ctx.feeds.refresh()
        ctx.detector.feeds_changed()
        return {"ok": True, "known_bad": len(ctx.feeds.bad_hosts), "popular": len(ctx.feeds.popular),
                "updated_at": ctx.feeds.updated_at}

    # ---- verdicts
    @adm.get("/verdicts")
    def list_verdicts(q: str = Query(default="", max_length=253), limit: int = Query(default=100, le=500),
                      min_score: int = Query(default=0, ge=0, le=100)):
        rows = db.rows("SELECT host, score, category, reasons, source, expires_at FROM verdicts WHERE expires_at>? "
                       "AND host LIKE ? ESCAPE '\\' AND score>=? ORDER BY score DESC, expires_at DESC LIMIT ?",
                       (time.time(), "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
                        min_score, limit))
        for r in rows:
            r["reasons"] = json.loads(r["reasons"])
        return {"verdicts": rows}

    @adm.delete("/verdicts/{host}")
    def forget_verdict(host: str):
        h = _clean_domain(host)
        if not h:
            raise HTTPException(400, "Enter a web address like example.com")
        db.run("DELETE FROM verdicts WHERE host=?", (h,))
        ctx.detector._mem.pop(h, None)
        return {"ok": True}

    @adm.post("/verdicts/recheck")
    async def recheck(body: HostBody):
        h = _clean_domain(body.host)
        if not h:
            raise HTTPException(400, "Enter a web address like example.com")
        a = await ctx.detector.assess(h, force_deep=True, budget=15)
        return {"host": h, **a.to_dict(), "ai_enabled": ctx.detector.judge.enabled}

    @adm.post("/verdicts/label")
    def label(body: LabelBody):
        """A human label is the strongest training signal there is: it becomes a permanent override, a
        custom-list entry (so peers and the harness learn it too) and a fresh verdict."""
        from .. import domains
        h = _clean_domain(body.host)
        if not h:
            raise HTTPException(400, "Enter a web address like example.com")
        reg = domains.registered_domain(h) or h
        bad = body.label == "bad"
        name = "block" if bad else "allow"
        path = feeds_dir / f"custom_{name}.txt"
        _write_list(path, sorted(set(_read_list(path)) | {reg}), LIST_HEADERS[name])
        other = feeds_dir / f"custom_{'allow' if bad else 'block'}.txt"
        if reg in set(_read_list(other)):
            _write_list(other, sorted(set(_read_list(other)) - {reg}), LIST_HEADERS["allow" if bad else "block"])
        db.add_override(reg, "block" if bad else "allow", None, None)
        db.verdict_put(h, 100 if bad else 0, "known_threat" if bad else None, ["Labelled by the administrator"],
                       "override", 30 * 86400)
        ctx.detector._mem.pop(h, None)
        ctx.feeds.load_local()
        ctx.detector.feeds_changed()
        harness = CORPUS_DATA / ("phish_extra.txt" if bad else "legit_extra.txt")
        _write_list(harness, sorted(set(_read_list(harness)) | {f"https://{h}/"}),
                    LIST_HEADERS["phish_extra" if bad else "legit_extra"])
        return {"ok": True, "registered": reg, "list": name}

    # ---- callers
    @adm.get("/callers")
    def get_callers():
        if not callers:
            return {"overrides": [], "hot": [], "categories": list(CALLER_CATEGORIES)}
        rows = conn.execute("SELECT nhash, category, note, created_at FROM caller_overrides "
                            "ORDER BY created_at DESC LIMIT 500").fetchall()
        return {"overrides": [{"nhash": r[0], "category": r[1], "note": r[2], "created_at": r[3]} for r in rows],
                "hot": callers.hot_numbers(), "categories": list(CALLER_CATEGORIES)}

    @adm.post("/callers/override")
    def caller_override(body: CallerOverrideBody):
        if not callers:
            raise HTTPException(503, "caller store not mounted")
        try:
            callers.set_override(body.number, body.category, body.note)
        except ValueError:
            raise HTTPException(400, "Unknown category")
        return {"ok": True}

    @adm.delete("/callers/override/{nhash}")
    def caller_override_delete(nhash: str):
        if not _HEX64.match(nhash):
            raise HTTPException(400, "bad hash")
        conn.execute("DELETE FROM caller_overrides WHERE nhash=?", (nhash,))
        conn.commit()
        return {"ok": True}

    # ---- jobs + runs
    @adm.get("/jobs")
    def jobs():
        return {"jobs": runner.list()}

    @adm.post("/jobs")
    def start_job(body: JobBody):
        try:
            job = runner.start(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return job.to_dict()

    @adm.get("/jobs/{job_id}")
    def job(job_id: int):
        j = runner.jobs.get(job_id)
        if not j:
            raise HTTPException(404, "No such job")
        return j.to_dict(with_log=True)

    @adm.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: int):
        if not runner.cancel(job_id):
            raise HTTPException(404, "No running job with that id")
        return {"ok": True}

    @adm.get("/runs")
    def runs():
        out = []
        if CORPUS_RUNS.exists():
            for p in sorted(CORPUS_RUNS.glob("*.report.json"), key=lambda p: p.stat().st_mtime):
                try:
                    r = json.loads(p.read_text())
                except ValueError:
                    continue
                out.append({"run_id": r.get("run_id"), "generated": r.get("generated"), "metrics": r.get("metrics"),
                            "sample_counts": r.get("sample_counts"), "thresholds": r.get("thresholds")})
            have = {o["run_id"] for o in out}
            for p in sorted(CORPUS_RUNS.glob("*.jsonl")):
                if p.stem not in have:
                    out.append({"run_id": p.stem, "generated": None, "metrics": None, "unreported": True})
        return {"runs": out}

    @adm.get("/runs/{run_id}")
    def run_report(run_id: str):
        if not _RUN_ID.match(run_id):
            raise HTTPException(400, "bad run id")
        p = CORPUS_RUNS / f"{run_id}.report.json"
        if not p.exists():
            raise HTTPException(404, "No report for that run; run `report` first")
        return json.loads(p.read_text())

    # ---- ai
    @adm.get("/ai")
    async def get_ai():
        return await ai_view()

    @adm.post("/ai")
    def set_ai(body: AIBody):
        if body.node is not None:
            if body.node == "off":
                cfg = {"provider": "none"}
                ai_state["node"] = ""
            elif body.node in nodes:
                n = nodes[body.node]
                if body.base_url or body.model:
                    n.update({k: v for k, v in (("base_url", body.base_url), ("model", body.model)) if v})
                    db.kv_set("admin:ai_nodes", json.dumps({k: {"base_url": v["base_url"], "model": v["model"]}
                                                            for k, v in nodes.items()}))
                cfg = {"provider": "openai", "base_url": n["base_url"], "model": n["model"]}
                ai_state["node"] = body.node
            else:
                raise HTTPException(404, "No such node")
        else:
            if not body.provider:
                raise HTTPException(400, "node or provider is required")
            cfg = {"provider": body.provider, "base_url": body.base_url or s.llm_base_url, "model": body.model or s.llm_model}
            if body.api_key:
                cfg["api_key"] = body.api_key
            ai_state["node"] = ""
        apply_ai(cfg)
        db.kv_set("admin:ai", json.dumps({k: v for k, v in cfg.items() if k != "api_key"}))
        if cfg.get("api_key"):
            db.kv_set("admin:ai_key", cfg["api_key"])
        db.kv_set("admin:ai_node", ai_state["node"])
        return {"ok": True, "active": active_ai()}

    @adm.post("/ai/test")
    async def test_ai(body: URLBody):
        """Fetch the page the way the pipeline does and ask the judge: what the model says before it is
        allowed to move a score."""
        from .. import content, domains
        from ..rdap import domain_age_days
        h = _clean_domain(body.url)
        if not h:
            raise HTTPException(400, "Enter a web address like example.com")
        if not ctx.detector.judge.enabled:
            raise HTTPException(400, "AI review is off; pick a node first")
        reg = domains.registered_domain(h)
        t = time.time()
        page = await content.inspect(ctx.detector.scan_client, h, timeout=8.0)
        try:
            age = await domain_age_days(ctx.detector.api_client, reg)
        except Exception:
            age = None
        if not page.fetched:
            return {"host": h, "fetched": False, "verdict": None, "ms": int((time.time() - t) * 1000)}
        verdict = await ctx.detector.judge.judge(h, age, page.features, page.text_excerpt, timeout=90)
        return {"host": h, "fetched": True, "page_score": page.score, "page_reasons": page.reasons, "age_days": age,
                "verdict": verdict, "ms": int((time.time() - t) * 1000), "model": s.llm_model,
                "node": ai_state["node"] or None}

    # ---- peers
    @adm.get("/peers")
    def peers():
        rows = conn.execute("SELECT id, name, url, created_at, last_sync, last_result FROM peers ORDER BY id").fetchall()
        toks = conn.execute("SELECT id, name, created_at, last_seen FROM peer_tokens WHERE revoked=0 ORDER BY id").fetchall()
        return {"peers": [{"id": r[0], "name": r[1], "url": r[2], "created_at": r[3], "last_sync": r[4], "last_result": r[5]}
                          for r in rows],
                "tokens": [{"id": t[0], "name": t[1], "created_at": t[2], "last_seen": t[3]} for t in toks]}

    @adm.post("/peers")
    def add_peer(body: PeerBody):
        url = body.url.strip().rstrip("/")
        if not re.match(r"^https?://[A-Za-z0-9.\-]+(:\d{1,5})?$", url):
            raise HTTPException(400, "url must be like https://guard.example.com")
        # [TESTING-PHASE] peers over plain http:// (the tailnet encrypts the wire) only while testing
        if url.startswith("http://") and not getattr(s, "testing_phase", False):
            raise HTTPException(400, "Peers must use https:// (plain http is a testing-phase allowance)")
        cur = conn.execute("INSERT INTO peers(name, url, token, created_at) VALUES (?,?,?,?)",
                           (body.name.strip(), url, body.token.strip(), time.time()))
        conn.commit()
        return {"id": cur.lastrowid}

    @adm.delete("/peers/{peer_id}")
    def delete_peer(peer_id: int):
        conn.execute("DELETE FROM peers WHERE id=?", (peer_id,))
        conn.commit()
        return {"ok": True}

    @adm.post("/peers/tokens")
    def mint_peer_token(body: PeerTokenBody):
        """A token another node presents to pull THIS node's knowledge. Shown once."""
        tok = "gp_" + secrets.token_urlsafe(32)
        cur = conn.execute("INSERT INTO peer_tokens(name, token_hash, created_at) VALUES (?,?,?)",
                           (body.name.strip(), _hash_token(tok), time.time()))
        conn.commit()
        return {"id": cur.lastrowid, "name": body.name.strip(), "token": tok}

    @adm.delete("/peers/tokens/{token_id}")
    def revoke_peer_token(token_id: int):
        cur = conn.execute("UPDATE peer_tokens SET revoked=1 WHERE id=? AND revoked=0", (token_id,))
        conn.commit()
        if cur.rowcount != 1:
            raise HTTPException(404, "No such token")
        return {"ok": True}

    async def do_sync(peer_id: int, name: str, url: str, token: str, actor: str = "dashboard") -> dict:
        http = getattr(ctx.detector, "api_client", None)
        if http is None:
            raise HTTPException(503, "no HTTP client")
        try:
            r = await http.get(url + "/api/admin/export", headers={"Authorization": f"Bearer {token}"}, timeout=60)
            r.raise_for_status()
            exp = r.json()
            if not isinstance(exp, dict):
                raise ValueError("export is not an object")
            res = import_knowledge(exp, f"peer:{name}")
            res["app_releases"] = await releases.pull_from_peer(http, url, token, exp.get("app_releases") or [], f"peer:{name}")
            if res.get("replicated", {}).get("overrides"):
                ctx.detector._mem.clear()
        except (httpx.HTTPError, ValueError) as exc:
            result = f"failed: {type(exc).__name__}: {str(exc)[:120]}"
            conn.execute("UPDATE peers SET last_sync=?, last_result=? WHERE id=?", (time.time(), result, peer_id))
            conn.commit()
            raise HTTPException(502, result)
        result = json.dumps(res)
        conn.execute("UPDATE peers SET last_sync=?, last_result=? WHERE id=?", (time.time(), result, peer_id))
        conn.commit()
        clusters = getattr(app.state, "clusters", None)
        rep = res.get("replicated", {})
        changed = any(v for k, v in res.items() if isinstance(v, int)) or any(v for k, v in rep.items() if isinstance(v, int))
        if clusters is not None and (actor != "scheduler" or changed):   # the frequent scheduler only audits real changes
            clusters.audit(actor, "peer_sync", f"{name}: {result[:150]}")
        return {"ok": True, "peer": name, "result": res}

    @adm.post("/peers/{peer_id}/sync")
    async def sync_peer(peer_id: int):
        row = conn.execute("SELECT name, url, token FROM peers WHERE id=?", (peer_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such peer")
        return await do_sync(peer_id, *row)

    async def _peer_sync_loop():
        """Pull from every peer on a schedule, so both nodes learn from each other's labels and deep
        verdicts without anyone pressing a button. Failures are recorded on the peer row, not raised."""
        await asyncio.sleep(20)                       # first pass shortly after start, then on the interval
        down: set[str] = set()
        while True:
            for pid, name, url, token in conn.execute("SELECT id, name, url, token FROM peers").fetchall():
                try:
                    await do_sync(pid, name, url, token, actor="scheduler")
                    if name in down:
                        down.discard(name)
                        log.info("peer %s reachable again; synced", name)
                except HTTPException as exc:
                    if name not in down:              # log the transition, not every attempt while it is away
                        down.add(name)
                        log.warning("peer sync %s failed (will keep retrying quietly): %s", name, exc.detail)
                except Exception:   # pragma: no cover
                    log.exception("peer sync %s failed", name)
            await asyncio.sleep(PEER_SYNC_HOURS * 3600)

    if PEER_SYNC_HOURS > 0:
        @app.on_event("startup")
        async def _start_peer_sync():
            try:
                asyncio.get_running_loop().create_task(_peer_sync_loop())
            except RuntimeError:   # pragma: no cover
                pass

    @adm.post("/import")
    def import_export(body: ImportBody):
        try:
            return {"ok": True, "result": import_knowledge(body.export, body.source[:60])}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    # ---- sentinel
    @adm.get("/sentinel")
    def sentinel():
        return _sentinel_status()

    app.include_router(adm)

    # export is reachable with a peer token as well as the dashboard session
    @app.get("/api/admin/export", tags=["admin-panel"])
    def export(who: str = Depends(session_or_peer)):
        exp = export_knowledge()
        clusters = getattr(app.state, "clusters", None)
        if clusters is not None and who != "dashboard":
            clusters.audit(who, "export_knowledge", f"{len(exp['verdicts'])} verdicts, {len(exp['indicators'])} indicators")
        return exp

    @app.get("/admin")
    def admin_page():
        return FileResponse(STATIC / "admin.html")

    app.state.admin = {"runner": runner, "nodes": nodes, "export": export_knowledge, "import": import_knowledge}
    return app.state.admin
