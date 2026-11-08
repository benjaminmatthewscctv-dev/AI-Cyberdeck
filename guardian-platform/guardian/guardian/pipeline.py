"""The tiered decision pipeline.

  1. Your overrides (approvals, denials, manual lists)          instant
  2. Verdict cache                                              instant
  3. Threat feeds (known scam/malware hosts)                    instant
  4. Popular-site list                                          instant
  5. Hostname heuristics                                        < 1 ms
  6. Grey zone only: domain age + page inspection + AI review   capped by DEEP_CHECK_BUDGET_SECONDS

Low-risk unknown domains are answered immediately and reviewed in the background; if the review
finds a problem, the next lookup is blocked. One verdict protects every device on the service.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx

from . import content, domains
from .heuristics import CATEGORY_RANK, Assessment, analyze_hostname
from .llm import LLMJudge
from .rdap import age_points, domain_age_days

log = logging.getLogger("guardian.pipeline")

ESCALATE = {"remote_access", "credential_harvest", "fake_support", "payment_scam", "impersonation"}
HARD_EVIDENCE = {"remote_access", "credential_harvest", "payment_scam", "known_threat"}
TTL = {"popular": 86400, "feed": 6 * 3600, "deep": 86400, "quick": 3600}
DEEP_TASK_CAP_S = 12.0


@dataclass
class Device:
    id: int | None
    name: str
    mode: str = "standard"


@dataclass
class Decision:
    action: str  # allow | block | hold
    assessment: Assessment
    override: str | None = None
    event_id: int | None = None


class DeviceRegistry:
    def __init__(self, db, settings):
        self.db, self.s = db, settings
        self.by_ip: dict[str, Device] = {}
        self.reload()

    def reload(self) -> None:
        self.by_ip = {d["ip"]: Device(d["id"], d["name"], d["mode"]) for d in self.db.list_devices()}

    def for_ip(self, ip: str) -> Device:
        return self.by_ip.get(ip) or Device(None, f"Unknown device ({ip})", self.s.default_device_mode)


class Detector:
    def __init__(self, settings, db, feeds, notifier, api_client: httpx.AsyncClient,
                 scan_client: httpx.AsyncClient, judge: LLMJudge):
        self.s, self.db, self.feeds, self.notifier = settings, db, feeds, notifier
        self.api_client, self.scan_client, self.judge = api_client, scan_client, judge
        self._mem: dict[str, tuple[float, Assessment]] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._queued: set[str] = set()
        self._workers: list[asyncio.Task] = []
        self.stopped_count = 0

    async def start(self, workers: int = 3) -> None:
        self._workers = [asyncio.create_task(self._background_worker()) for _ in range(workers)]

    def feeds_changed(self) -> None:
        """Called after a feed refresh: forget verdicts that depended on the old lists."""
        self._mem.clear()
        self.db.run("DELETE FROM verdicts WHERE source IN ('feed','popular','heuristic')")

    # -- cache ----------------------------------------------------------
    def _cache_get(self, host: str) -> Assessment | None:
        hit = self._mem.get(host)
        if hit and hit[0] > time.time():
            return hit[1]
        row = self.db.verdict_get(host)
        if row:
            a = Assessment(row["score"], row["category"], row["reasons"], row["source"], row["source"] == "deep")
            self._mem[host] = (row["expires_at"], a)
            return a
        return None

    def _cache_put(self, host: str, a: Assessment, ttl: float) -> None:
        if len(self._mem) > 100_000:
            self._mem.clear()
        self._mem[host] = (time.time() + ttl, a)
        self.db.verdict_put(host, a.score, a.category, a.reasons, a.source, ttl)

    # -- decisions ------------------------------------------------------
    def action_for(self, a: Assessment, device: Device) -> str:
        threshold = self.s.strict_threshold if device.mode == "strict" else self.s.block_threshold
        if a.score < threshold:
            return "allow"
        return "hold" if a.category in ESCALATE else "block"

    async def decide(self, qname: str, device: Device) -> Decision:
        host = domains.normalize(qname)
        if domains.should_skip(host):
            return Decision("allow", Assessment(source="skipped"))
        reg = domains.registered_domain(host)
        override = self.db.override_for(domains.parents(host, reg), device.id)
        if override == "allow":
            return Decision("allow", Assessment(source="override"), override="allow")
        if override == "block":
            a = Assessment(100, None, ["Blocked by your settings"], "override")
            return Decision("block", a, "block", self._record(host, reg, device, a, "block"))

        a = await self.assess(host, reg)
        action = self.action_for(a, device)
        event_id = self._record(host, reg, device, a, action) if action != "allow" else None
        return Decision(action, a, event_id=event_id)

    async def assess(self, host: str, reg: str | None = None, force_deep: bool = False,
                     budget: float | None = None) -> Assessment:
        reg = reg or domains.registered_domain(host)
        # feeds first: a host listed since the last check must not ride a stale "allow" verdict
        source = self.feeds.known_bad(host, reg)
        if source:
            a = Assessment(100, "known_threat", [f"Listed as dangerous by {source}"], "feed")
            self._cache_put(host, a, TTL["feed"])
            return a
        cached = None if force_deep else self._cache_get(host)
        if cached:
            return cached

        if self.feeds.is_popular(host, reg) and not force_deep:
            a = Assessment(0, None, [], "popular")
            self._cache_put(host, a, TTL["popular"])
            return a

        quick = analyze_hostname(host)
        if quick.score < self.s.deep_check_threshold and not force_deep:
            self._cache_put(host, quick, TTL["quick"])
            self._enqueue(host, reg)
            return quick

        task = self._inflight.get(host)
        if task is None:
            task = asyncio.create_task(self._deep(host, reg, quick))
            self._inflight[host] = task
            task.add_done_callback(lambda _t, h=host: self._inflight.pop(h, None))
        try:
            return await asyncio.wait_for(asyncio.shield(task), budget or self.s.deep_check_budget_s)
        except asyncio.TimeoutError:
            # The check keeps running and caches its answer for the next lookup.
            if self.s.fail_closed and quick.score >= self.s.strict_threshold:
                return Assessment(max(quick.score, self.s.block_threshold), quick.category or "suspicious",
                                  quick.reasons + ["Still checking this site"], "timeout")
            return quick

    async def _deep(self, host: str, reg: str, quick: Assessment) -> Assessment:
        a = Assessment(quick.score, quick.category, list(quick.reasons), "deep", deep=True)
        try:
            age_task = asyncio.create_task(domain_age_days(self.api_client, reg))
            page_task = asyncio.create_task(content.inspect(self.scan_client, host, timeout=6.0))
            done = await asyncio.wait_for(asyncio.gather(age_task, page_task, return_exceptions=True),
                                          DEEP_TASK_CAP_S)
            age = done[0] if not isinstance(done[0], BaseException) else None
            page = done[1] if not isinstance(done[1], BaseException) else content.ContentResult()

            points, reason = age_points(age)
            if points:
                a.add(points, reason)
            if page.fetched:
                a.merge(page.score, page.reasons, page.category)

            if self.judge.enabled and page.fetched and a.score >= 15:
                verdict = await self.judge.judge(host, age, page.features, page.text_excerpt,
                                                 timeout=getattr(self.s, "llm_timeout_s", 6.0))
                if verdict:
                    self._apply_llm(a, verdict)
        except Exception as exc:  # never let one odd site break resolution
            # the site name is the family's browsing: keep it out of the log; the trace is for debugging
            log.warning("Deep check failed (%s)", type(exc).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
        a.clamp()
        self._cache_put(host, a, TTL["deep"])
        return a

    @staticmethod
    def _apply_llm(a: Assessment, v: dict) -> None:
        conf, cat = v["confidence"], v["category"]
        reason = f"AI review: {v['reason']}" if v["reason"] else None
        if v["verdict"] == "malicious" and conf >= 0.6:
            a.score = max(a.score + 25, 80 if conf >= 0.8 else 0)
            if cat != "none" and (a.category is None or CATEGORY_RANK.get(cat, 0) > CATEGORY_RANK[a.category]):
                a.category = cat
        elif v["verdict"] == "suspicious":
            a.score += 10
        elif v["verdict"] == "safe" and conf >= 0.8 and a.category not in HARD_EVIDENCE:
            # The model may soften a borderline call, never overrule hard evidence.
            a.score = max(0, a.score - 15)
        if reason:
            a.reasons.append(reason)

    # -- background review ----------------------------------------------
    def _enqueue(self, host: str, reg: str) -> None:
        if host in self._queued or self.s.offline:
            return
        try:
            self._queue.put_nowait((host, reg))
            self._queued.add(host)
        except asyncio.QueueFull:
            pass

    async def _background_worker(self) -> None:
        while True:
            host, reg = await self._queue.get()
            try:
                age = await domain_age_days(self.api_client, reg)
                if age is not None and age < 60:
                    await self._deep(host, reg, analyze_hostname(host))
            except Exception as exc:
                log.warning("Background review failed (%s)", type(exc).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
            finally:
                self._queued.discard(host)
                self._queue.task_done()

    # -- events ---------------------------------------------------------
    def _record(self, host: str, reg: str, device: Device, a: Assessment, action: str) -> int:
        status = "pending" if action == "hold" else "blocked"
        existing = self.db.recent_event(device.id, reg, status, 3600 if status == "pending" else 600)
        if existing:
            return existing["id"]
        self.stopped_count += 1
        event_id = self.db.add_event(device.id, device.name, host, reg, a.category, a.score, a.reasons, status)
        if status == "pending":
            asyncio.create_task(self.notifier.hold(device.name, a.category))
        # which site and whose device are in the event row (admin only), not in the server log
        log.info("%s event %d (score %d, %s)", status.upper(), event_id, a.score, a.category)
        return event_id
