"""Active scanning — the home PC does the heavy thinking in the background.

Fast answers always come from rules (and from the AI if it answers in time).
Anything left uncertain goes in a queue; whenever the AI node on the home PC is
reachable, this worker drains it with a slower, deeper review. If a deeper look
turns a 'caution' into 'scam likely', the person (and their trusted contact,
for high scores) gets a follow-up alert.

Queued content is deleted the moment it has been reviewed, and anything older
than 48 hours is dropped unreviewed — the queue is a waiting room, not a log.

The same worker runs the schedules: anomaly explanations, the daily breach
re-check, and Monday-morning local briefs.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time

from .ai import merge
from .checker import level

log = logging.getLogger("guardian.features.scanner")
MAX_AGE = 48 * 3600


class Scanner:
    def __init__(self, store, ai, notify=None, breach=None, brief_fn=None, push_brief=None,
                 interval: int = 60):
        self.store, self.ai, self.notify = store, ai, notify
        self.breach, self.brief_fn, self.push_brief = breach, brief_fn, push_brief
        self.interval = interval
        self._task: asyncio.Task | None = None
        self._last_breach = 0.0
        self._last_brief_week = None

    def enqueue(self, device: str, feature: str, payload: str, rule_score: int):
        self.store.x("INSERT INTO scan_queue(ts,device,feature,payload,rule_score) VALUES(?,?,?,?,?)",
                     (int(time.time()), device, feature, payload[:8000], rule_score))

    def pending(self) -> int:
        return self.store.q("SELECT COUNT(*) n FROM scan_queue WHERE status='pending'")[0]["n"]

    async def drain(self, limit: int = 20) -> list[dict]:
        now = int(time.time())
        self.store.x("DELETE FROM scan_queue WHERE status='pending' AND ts<?", (now - MAX_AGE,))
        self.store.x("DELETE FROM scan_queue WHERE status!='pending' AND ts<?", (now - 7 * 86400,))
        if not self.ai or not await self.ai.health():
            return []
        out = []
        for r in self.store.q("SELECT * FROM scan_queue WHERE status='pending' ORDER BY ts LIMIT ?", (limit,)):
            ai = await self.ai.judge(
                "Deep review: take your time. Is this a scam? It was flagged as uncertain earlier.", r["payload"])
            if ai is None:
                break  # node went away mid-drain; try again next round
            v = merge({"score": r["rule_score"], "reasons": [], "hard": False, "category": "unknown"}, ai)
            v["level"] = level(v["score"])
            self.store.x("UPDATE scan_queue SET status='done', payload=NULL, result=? WHERE id=?",
                         (json.dumps({k: v[k] for k in ("score", "level", "category")}), r["id"]))
            escalated = v["level"] == "scam_likely" and r["rule_score"] < 70
            if escalated and self.notify:
                await self.notify(r["device"], v["category"],
                                  "Something you checked earlier looks like a scam after a closer look. "
                                  "Don't reply or pay. Open Guardian for details.",
                                  escalate=v["score"] >= 85)
            out.append({"id": r["id"], "score": v["score"], "escalated": escalated})
        return out

    async def explain_anomalies(self):
        rows = self.store.q("SELECT id, reasons, score FROM anomalies WHERE explained IS NULL LIMIT 10")
        for r in rows:
            reasons = json.loads(r["reasons"])
            text = None
            if self.ai and self.ai.available():
                text = await self.ai.write(
                    "In two short sentences, explain to a worried adult child why this could be a scam "
                    "in progress and what to do (call their parent). Do not invent details.",
                    "\n".join(f"- {x}" for x in reasons))
            text = text or ("This pattern often means someone is being talked into paying or giving access. "
                            "A quick, friendly call to check in is the best next step.")
            self.store.x("UPDATE anomalies SET explained=? WHERE id=?", (text, r["id"]))

    async def schedules(self, now: float | None = None):
        now = now or time.time()
        if self.breach and now - self._last_breach > 86400:
            self._last_breach = now
            try:
                await self.breach.run_once(self.notify)
            except Exception:  # noqa: BLE001 — a third-party outage must not kill the worker
                log.exception("breach check failed")
        local = dt.datetime.fromtimestamp(now)
        wk = local.isocalendar()[:2]
        if self.brief_fn and local.weekday() == 0 and local.hour >= 8 and self._last_brief_week != wk:
            self._last_brief_week = wk
            regions = [r["region"] for r in self.store.q(
                "SELECT DISTINCT region FROM device_meta WHERE region IS NOT NULL")]
            for region in regions:
                b = await self.brief_fn(region)
                if self.push_brief:
                    await self.push_brief(region, b["body"])

    async def tick(self):
        await self.drain()
        await self.explain_anomalies()
        await self.schedules()

    async def _loop(self):
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("scanner tick failed")
            await asyncio.sleep(self.interval)

    def start(self):
        if not self._task:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None
