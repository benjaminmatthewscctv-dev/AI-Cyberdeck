"""Shadow mode — score everything, block nothing, and keep the receipts.

Stage two of the testing flow: run Guardian on your own PC and phone for a week with SHADOW=1.
Every lookup and every extension check still goes through the real detector, but nothing is
blocked, nothing is held, and the trusted contact is never pinged. Instead each would-be block
lands in `shadow_verdicts`, and the Security Center shows them with two buttons:

    "That was fine"   -> adds a permanent allow override for the registered domain and marks
                         every shadow row for it as a false positive
    "Correct"         -> confirms the detector; nothing else changes

The running false-positive count on real traffic is the number a carrier will ask for first,
so it is computed here rather than left to a spreadsheet.

Privacy rule unchanged: only would-be *threats* are recorded. Allowed lookups are still only
counted, never logged, exactly as in enforcement mode.

Wiring (integrate.install):

    if shadow_enabled():
        ShadowStore(conn).install(detector)      # wraps detector.decide

Overrides the household set on purpose (manual block list) are still honoured in shadow mode,
because those are the person's explicit intent, not the detector's opinion.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

log = logging.getLogger("guardian.shadow")

DEDUPE_S = 600          # one row per registered domain per device per 10 minutes

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_verdicts (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    host TEXT NOT NULL,
    registered TEXT NOT NULL,
    device_id INTEGER,
    device_name TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'dns',        -- dns | extension
    would TEXT NOT NULL,                       -- block | hold | warn
    score INTEGER NOT NULL,
    category TEXT,
    reasons TEXT NOT NULL DEFAULT '[]',
    verdict TEXT NOT NULL DEFAULT 'open'       -- open | fine | correct
);
CREATE INDEX IF NOT EXISTS shadow_ts ON shadow_verdicts(ts DESC);
CREATE INDEX IF NOT EXISTS shadow_reg ON shadow_verdicts(registered);
"""


def shadow_enabled() -> bool:
    return os.environ.get("SHADOW", "0").strip().lower() in ("1", "true", "yes", "on")


class VerdictBody(BaseModel):
    verdict: str = Field(pattern=r"^(fine|correct)$")


class ShadowStore:
    def __init__(self, conn: sqlite3.Connection, db=None):
        self.conn = conn
        self.db = db                      # the core DB wrapper, for add_override
        conn.executescript(SCHEMA)
        conn.commit()
        self.active = False

    # ------------------------------------------------------------ recording
    def record(self, *, host: str, registered: str, would: str, score: int, category: str | None,
               reasons: list[str], device_id: int | None = None, device_name: str = "",
               source: str = "dns") -> int | None:
        now = time.time()
        dup = self.conn.execute(
            "SELECT id FROM shadow_verdicts WHERE registered=? AND IFNULL(device_id,-1)=IFNULL(?,-1) AND ts>?",
            (registered, device_id, now - DEDUPE_S)).fetchone()
        if dup:
            return None
        cur = self.conn.execute(
            "INSERT INTO shadow_verdicts(ts,host,registered,device_id,device_name,source,would,score,category,reasons)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (now, host, registered, device_id, device_name, source, would, int(score), category,
             json.dumps(reasons[:8])))
        self.conn.commit()
        log.info("SHADOW would %s (score %d, %s); row %d", would, score, category or "?", cur.lastrowid)
        return int(cur.lastrowid)

    # ------------------------------------------------------------ detector wrap
    def install(self, detector) -> None:
        """Wrap detector.decide so nothing blocks, holds, or notifies. Idempotent."""
        if getattr(detector, "_shadow_wrapped", False):
            return
        from guardian import domains
        from guardian.pipeline import Assessment, Decision

        store = self

        async def decide(qname: str, device) -> Decision:
            host = domains.normalize(qname)
            if domains.should_skip(host):
                return Decision("allow", Assessment(source="skipped"))
            reg = domains.registered_domain(host)
            override = detector.db.override_for(domains.parents(host, reg), device.id)
            if override == "allow":
                return Decision("allow", Assessment(source="override"), override="allow")
            if override == "block":                                   # explicit intent still wins
                a = Assessment(100, None, ["Blocked by your settings"], "override")
                return Decision("block", a, "block", detector._record(host, reg, device, a, "block"))
            a = await detector.assess(host, reg)
            action = detector.action_for(a, device)
            if action != "allow":
                store.record(host=host, registered=reg or host, would=action, score=a.score,
                             category=a.category, reasons=list(a.reasons),
                             device_id=device.id, device_name=device.name, source="dns")
            return Decision("allow", a)                               # never blocks in shadow mode

        detector.decide = decide
        detector._shadow_wrapped = True
        self._detector = detector
        self.active = True

    # ------------------------------------------------------------ queries
    def rows(self, days: int = 14, verdict: str | None = None, limit: int = 300) -> list[dict]:
        since = time.time() - days * 86400
        sql = "SELECT * FROM shadow_verdicts WHERE ts>?"
        args: list[Any] = [since]
        if verdict:
            sql += " AND verdict=?"
            args.append(verdict)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        cur = self.conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, tuple(r)))
            d["reasons"] = json.loads(d.get("reasons") or "[]")
            out.append(d)
        return out

    def summary(self, days: int = 14) -> dict:
        since = time.time() - days * 86400
        row = self.conn.execute(
            "SELECT COUNT(*), SUM(verdict='fine'), SUM(verdict='correct'), SUM(verdict='open'),"
            " COUNT(DISTINCT registered) FROM shadow_verdicts WHERE ts>?", (since,)).fetchone()
        total, fine, correct, open_, distinct = [int(x or 0) for x in row]
        judged = fine + correct
        return {
            "days": days, "active": self.active, "would_block": total, "distinct_domains": distinct,
            "fine": fine, "correct": correct, "open": open_,
            "false_positive_rate": round(fine / judged, 4) if judged else None,
            "ready_to_enforce": judged >= 20 and (fine / judged) <= 0.05 if judged else False,
        }

    def set_verdict(self, row_id: int, verdict: str) -> dict:
        r = self.conn.execute("SELECT registered FROM shadow_verdicts WHERE id=?", (row_id,)).fetchone()
        if not r:
            raise KeyError(row_id)
        reg = r[0]
        if verdict == "fine":
            # every shadow row for this domain was a false positive, and it never gets flagged again
            self.conn.execute("UPDATE shadow_verdicts SET verdict='fine' WHERE registered=?", (reg,))
            if self.db is not None:
                self.db.add_override(reg, "allow", None, None)
        else:
            self.conn.execute("UPDATE shadow_verdicts SET verdict='correct' WHERE id=?", (row_id,))
        self.conn.commit()
        return {"id": row_id, "registered": reg, "verdict": verdict}


# ---------------------------------------------------------------- routes
def mount_shadow(app: FastAPI, store: ShadowStore, require_auth: Callable) -> None:
    from fastapi import Depends
    r = APIRouter(prefix="/api/center/shadow", tags=["shadow"], dependencies=[Depends(require_auth)])

    @r.get("")
    def list_rows(days: int = 14, verdict: str | None = None):
        return {"summary": store.summary(days), "rows": store.rows(days, verdict)}

    @r.get("/summary")
    def summary(days: int = 14):
        return store.summary(days)

    @r.post("/{row_id}/verdict")
    def verdict(row_id: int, body: VerdictBody):
        try:
            return store.set_verdict(row_id, body.verdict)
        except KeyError:
            raise HTTPException(404, "No such shadow entry")

    app.include_router(r)
    app.state.shadow = store
