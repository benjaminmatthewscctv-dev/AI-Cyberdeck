"""A session is everything that happened between the first trigger and the point where things go quiet.

Lifecycle
    open(trigger_event)  ->  add(event)*  ->  close()  ->  Submission(tags, sequence, score, indicators, envelope)

At close:
    1. every free-text field is redacted (again — collectors already did it, this is belt and braces)
    2. attackshape.analyze_session gives tags / sequence / score
    3. indicators are pulled from the events: domains of *flagged* navs only, remote tools, crypto on clipboard
    4. the full redacted event list (+ optional window capture) is sealed to the analysis public key
    5. shadow mode writes the submission (minus the envelope) to the local log; enforce mode pushes it

Push only. The agent never exposes anything the server could call back into.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from guardian.guardian_addons import attackshape, sealed
from guardian.guardian_addons.redact import redact_event

from .config import Config

log = logging.getLogger("sentinel.session")


@dataclass
class Session:
    opened: float
    events: list[dict] = field(default_factory=list)
    last_event: float = 0.0
    danger: bool = False
    capture: bytes | None = None
    notified: bool = False

    def add(self, ev: dict) -> None:
        self.events.append(ev)
        self.last_event = float(ev.get("t", time.time()))

    def quiet_for(self, now: float) -> float:
        return now - max(self.last_event, self.opened)


@dataclass
class Submission:
    household: str
    kind: str
    started_at: float
    ended_at: float
    tags: list[str]
    sequence: str
    score: int
    indicators: list[dict]
    envelope: str | None
    envelope_fp: str | None
    shape: dict

    def body(self) -> dict:
        return {"household": self.household, "kind": self.kind, "started_at": self.started_at, "ended_at": self.ended_at,
                "tags": self.tags, "sequence": self.sequence, "score": self.score, "indicators": self.indicators,
                "envelope": self.envelope, "envelope_fp": self.envelope_fp}


def indicators_from(events: list[dict]) -> list[dict]:
    out, seen = [], set()

    def add(kind, value):
        key = (kind, value)
        if value and key not in seen:
            seen.add(key)
            out.append({"kind": kind, "value": value})
    for e in events:
        k = e.get("kind")
        if k == "nav" and e.get("rule") and e.get("category") is None:
            add("domain", e.get("domain", ""))
        if k == "nav" and e.get("verdict") in ("block", "hold", "warn"):
            add("domain", e.get("domain", ""))
        if k == "process" and e.get("rule", "").startswith("H1"):
            m = attackshape.REMOTE_TOOLS.search(e.get("name", "") + " " + e.get("path", ""))
            if m:
                add("tool", m.group(1).lower().replace(" ", ""))
        if k == "download" and e.get("rule") == "H5":
            m = attackshape.REMOTE_TOOLS.search(e.get("name", ""))
            if m:
                add("tool", m.group(1).lower().replace(" ", ""))
        for ind in e.get("indicators", []) or []:
            add(ind.get("kind", ""), ind.get("value", ""))
    return out[:50]


def build_submission(cfg: Config, s: Session, kind: str = "desktop") -> Submission:
    events = [redact_event(dict(e)) for e in s.events]
    shape = attackshape.analyze_session([e for e in events if e.get("kind") in
                                         ("transcript", "search", "nav", "call", "download", "process",
                                          "remote_session", "field_focus", "window", "clipboard")])
    d = shape.to_dict()
    payload = {"v": 1, "kind": kind, "events": events, "shape": d}
    if s.capture:
        payload["capture_jpeg_b64"] = base64.b64encode(s.capture).decode()
    envelope = fp = None
    if cfg.analysis_public_key:
        try:
            blob = sealed.seal(cfg.analysis_public_key, json.dumps(payload).encode())
            envelope, fp = base64.b64encode(blob).decode(), sealed.fingerprint(cfg.analysis_public_key)
        except sealed.SealError as exc:
            log.warning("could not seal session: %s", exc)
    return Submission(cfg.household, kind, s.opened, s.last_event or time.time(), d["tags"], d["sequence"], d["score"],
                      indicators_from(events), envelope, fp, d)


class Submitter:
    def __init__(self, cfg: Config, log_dir: Path):
        self.cfg = cfg
        self.log_dir = log_dir
        self.spool = log_dir / "spool"
        self.spool.mkdir(parents=True, exist_ok=True)

    def client(self) -> httpx.Client:
        kw: dict = {"base_url": self.cfg.server.rstrip("/"), "timeout": 20,
                    "headers": {"Authorization": f"Bearer {self.cfg.token}", "User-Agent": "GuardianSentinel/1.0"}}
        if self.cfg.client_cert and self.cfg.client_key:
            kw["cert"] = (self.cfg.client_cert, self.cfg.client_key)
        if self.cfg.ca_cert:
            kw["verify"] = self.cfg.ca_cert
        return httpx.Client(**kw)

    def refresh_key(self) -> bool:
        """Fetch the analysis public key once; refuse to change it silently afterwards."""
        try:
            with self.client() as c:
                r = c.get("/api/ingest/pubkey")
                r.raise_for_status()
                d = r.json()
        except httpx.HTTPError as exc:
            log.warning("pubkey fetch failed: %s", exc)
            return False
        if not d.get("public_key"):
            return False
        if self.cfg.analysis_public_key and d["public_key"] != self.cfg.analysis_public_key:
            log.error("server analysis key CHANGED (%s -> %s); refusing until you re-run `sentinel link`",
                      self.cfg.analysis_key_fp, d.get("fingerprint"))
            return False
        self.cfg.analysis_public_key, self.cfg.analysis_key_fp = d["public_key"], d.get("fingerprint", "")
        self.cfg.save()
        return True

    def submit(self, sub: Submission) -> dict:
        record = {"ts": time.time(), "mode": self.cfg.mode, **{k: v for k, v in sub.body().items() if k != "envelope"},
                  "labels": sub.shape.get("labels", {})}
        with (self.log_dir / "sessions.log").open("a") as f:
            f.write(json.dumps(record) + "\n")
        if not self.cfg.enforce:
            return {"ok": True, "shadow": True}
        return self._push(sub.body())

    def _push(self, body: dict, spool: bool = True) -> dict:
        try:
            with self.client() as c:
                r = c.post("/api/ingest/session", json=body)
                if r.status_code == 409:                      # key rotated; refetch and retry once
                    if self.refresh_key():
                        return {"ok": False, "retry": True}
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    # the server will never accept this body (revoked token, bad shape): don't keep it
                    log.warning("push rejected (%s); dropping", r.status_code)
                    return {"ok": False, "rejected": r.status_code}
                r.raise_for_status()
                return r.json()
        except httpx.HTTPError as exc:
            if not spool:
                return {"ok": False, "error": str(exc)[:120]}
            path = self.spool / f"{int(time.time() * 1000)}.json"
            path.write_text(json.dumps(body))
            log.warning("push failed (%s); spooled to %s", exc, path.name)
            return {"ok": False, "spooled": str(path)}

    def flush_spool(self) -> int:
        """Retry spooled sessions in order. A network failure stops the pass (nothing is re-spooled,
        so an outage never multiplies files); a definitive rejection quarantines that one file."""
        n = 0
        for p in sorted(self.spool.glob("*.json")):
            try:
                body = json.loads(p.read_text())
            except ValueError:
                p.unlink(); continue
            r = self._push(body, spool=False)
            if r.get("ok"):
                p.unlink(); n += 1
            elif r.get("rejected"):
                p.rename(p.with_suffix(".rejected"))
            else:
                break
        return n
