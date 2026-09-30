"""Scoring + metrics for the accuracy harness.

Three scorers, picked with --mode:
    offline   URL-only signals from guardian_addons.signals (no network, ~50k URLs/s)
    enriched  offline + RDAP domain age + CT certificate age (network, cached, ~5 URLs/s)
    full      the real Detector.assess() — feeds, popular list, heuristics, page fetch, optional LLM

Every result row records the individual signals that fired, so the report can answer the question
that actually matters: which signals earn their keep, and which ones are the false-positive factory.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "guardian"))

import httpx  # noqa: E402

from guardian import domains  # noqa: E402
from guardian.guardian_addons import signals  # noqa: E402

from .feeds import Sample  # noqa: E402


@dataclass
class Result:
    url: str
    label: int
    source: str
    score: int
    signals: dict[str, int]          # name -> points
    reasons: list[str] = field(default_factory=list)
    category: str = ""
    ms: float = 0.0
    error: str = ""


# ---------------------------------------------------------------- scorers
def score_offline(s: Sample) -> Result:
    t = time.perf_counter()
    try:
        sigs = signals.url_signals(s.url)
        return Result(s.url, s.label, s.source, signals.score(sigs), {x.name: x.points for x in sigs},
                      [x.reason for x in sigs], ms=(time.perf_counter() - t) * 1000)
    except Exception as e:   # malformed URLs in feeds are common
        return Result(s.url, s.label, s.source, 0, {}, [], ms=(time.perf_counter() - t) * 1000, error=str(e)[:80])


async def score_enriched(client: httpx.AsyncClient, s: Sample, sem: asyncio.Semaphore) -> Result:
    t = time.perf_counter()
    async with sem:
        try:
            extra = await signals.enrich(client, s.url)
            sigs = signals.url_signals(s.url, **extra)
            return Result(s.url, s.label, s.source, signals.score(sigs), {x.name: x.points for x in sigs},
                          [x.reason for x in sigs], ms=(time.perf_counter() - t) * 1000)
        except Exception as e:
            return Result(s.url, s.label, s.source, 0, {}, [], ms=(time.perf_counter() - t) * 1000, error=str(e)[:80])


async def score_full(detector, s: Sample, sem: asyncio.Semaphore, budget: float) -> Result:
    """The real pipeline. Signals here are the detector's reasons (one point-bucket each), plus the
    URL-only signals so the two layers can be compared in one run."""
    t = time.perf_counter()
    async with sem:
        try:
            host = domains.normalize(s.url.split("://")[-1].split("/")[0].split(":")[0])
            reg = domains.registered_domain(host)
            a = await detector.assess(host, reg, force_deep=True, budget=budget)
            sigs = {x.name: x.points for x in signals.url_signals(s.url)}
            sigs["pipeline:" + (a.category or "none")] = a.score
            return Result(s.url, s.label, s.source, a.score, sigs, list(a.reasons or []), a.category or "",
                          (time.perf_counter() - t) * 1000)
        except Exception as e:
            return Result(s.url, s.label, s.source, 0, {}, [], ms=(time.perf_counter() - t) * 1000, error=str(e)[:80])


async def run_scoring(samples: list[Sample], mode: str = "offline", concurrency: int = 16,
                      budget: float = 8.0, progress=None) -> list[Result]:
    if mode == "offline":
        out = []
        for i, s in enumerate(samples):
            out.append(score_offline(s))
            if progress and i % 2000 == 0:
                progress(i, len(samples))
        return out
    sem = asyncio.Semaphore(concurrency)
    if mode == "enriched":
        async with httpx.AsyncClient() as client:
            tasks = [score_enriched(client, s, sem) for s in samples]
            return await _gather(tasks, progress)
    if mode == "full":
        det = _make_detector()
        try:
            tasks = [score_full(det, s, sem, budget) for s in samples]
            return await _gather(tasks, progress)
        finally:
            await det.api_client.aclose()
            await det.scan_client.aclose()
    raise ValueError(mode)


async def _gather(tasks, progress):
    out = []
    for i, coro in enumerate(asyncio.as_completed(tasks)):
        out.append(await coro)
        if progress and i % 50 == 0:
            progress(i, len(tasks))
    return out


def _make_detector():
    """A real Detector wired the way main.py does it, but with no DNS server and no DB writes."""
    from guardian.config import Settings
    from guardian.db import DB
    from guardian.feeds import FeedStore
    from guardian.llm import LLMJudge
    from guardian.notify import Notifier
    from guardian.pipeline import Detector
    s = Settings(data_dir=HERE / "data" / "detector", offline=False, admin_password="harness",
                 session_secret="h" * 64, public_host="harness.local", lan_subnets="127.0.0.1/32", wg_enabled=False)
    db = DB(":memory:")
    api = httpx.AsyncClient()
    scan = httpx.AsyncClient()
    feeds = FeedStore(s, api)
    return Detector(s, db, feeds, Notifier(s, api), api, scan, LLMJudge(s, api))


# ---------------------------------------------------------------- metrics
def confusion(results: list[Result], threshold: int) -> dict:
    tp = sum(1 for r in results if r.label == 1 and r.score >= threshold)
    fn = sum(1 for r in results if r.label == 1 and r.score < threshold)
    fp = sum(1 for r in results if r.label == 0 and r.score >= threshold)
    tn = sum(1 for r in results if r.label == 0 and r.score < threshold)
    pos, neg = tp + fn, fp + tn
    recall = tp / pos if pos else 0.0
    fpr = fp / neg if neg else 0.0
    precision = tp / (tp + fp) if tp + fp else 0.0
    return {"threshold": threshold, "tp": tp, "fn": fn, "fp": fp, "tn": tn, "recall": round(recall, 4),
            "fpr": round(fpr, 5), "precision": round(precision, 4),
            "f1": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0}


def sweep(results: list[Result], thresholds=range(20, 96, 5)) -> list[dict]:
    return [confusion(results, t) for t in thresholds]


def per_signal(results: list[Result], threshold: int) -> list[dict]:
    """For each signal: how often it fires on phish vs legit, its lift, and how much of the block
    decision it is responsible for (blocks that would flip to allow without it)."""
    pos = sum(1 for r in results if r.label == 1) or 1
    neg = sum(1 for r in results if r.label == 0) or 1
    stats: dict[str, dict] = defaultdict(lambda: {"on_phish": 0, "on_legit": 0, "sole_tp": 0, "sole_fp": 0, "points": 0})
    for r in results:
        for name, pts in r.signals.items():
            st = stats[name]
            st["points"] += pts
            if r.label == 1:
                st["on_phish"] += 1
            else:
                st["on_legit"] += 1
            if r.score >= threshold and r.score - pts < threshold:      # this signal tipped the verdict
                st["sole_tp" if r.label == 1 else "sole_fp"] += 1
    rows = []
    for name, st in stats.items():
        n = st["on_phish"] + st["on_legit"]
        phish_rate, legit_rate = st["on_phish"] / pos, st["on_legit"] / neg
        rows.append({"signal": name, "fires": n, "on_phish": st["on_phish"], "on_legit": st["on_legit"],
                     "phish_rate": round(phish_rate, 4), "legit_rate": round(legit_rate, 5),
                     "lift": round(phish_rate / legit_rate, 1) if legit_rate else float("inf"),
                     "tipped_blocks": st["sole_tp"], "tipped_false_blocks": st["sole_fp"],
                     "avg_points": round(st["points"] / n, 1) if n else 0})
    rows.sort(key=lambda x: (-x["tipped_false_blocks"], -x["on_phish"]))
    return rows


def ablation(results: list[Result], threshold: int) -> list[dict]:
    """Remove one signal at a time: what happens to recall and FPR? Big FPR drop + small recall drop = cut it."""
    base = confusion(results, threshold)
    names = sorted({n for r in results for n in r.signals})
    rows = []
    for name in names:
        adj = [Result(r.url, r.label, r.source, max(0, r.score - r.signals.get(name, 0)), {}) for r in results]
        c = confusion(adj, threshold)
        rows.append({"without": name, "recall": c["recall"], "fpr": c["fpr"],
                     "recall_delta": round(c["recall"] - base["recall"], 4), "fpr_delta": round(c["fpr"] - base["fpr"], 5)})
    rows.sort(key=lambda x: x["fpr_delta"])
    return rows


def worst_false_positives(results: list[Result], threshold: int, n: int = 40) -> list[dict]:
    fps = [r for r in results if r.label == 0 and r.score >= threshold]
    fps.sort(key=lambda r: (-r.score, r.url))
    return [{"url": r.url, "score": r.score, "signals": r.signals, "reasons": r.reasons[:3]} for r in fps[:n]]


def missed(results: list[Result], threshold: int, n: int = 40) -> list[dict]:
    fns = [r for r in results if r.label == 1 and r.score < threshold]
    fns.sort(key=lambda r: (r.score, r.url))
    return [{"url": r.url, "score": r.score, "signals": r.signals, "source": r.source} for r in fns[:n]]


def by_source(results: list[Result], threshold: int) -> dict[str, dict]:
    out = {}
    for src in sorted({r.source for r in results}):
        sub = [r for r in results if r.source == src]
        c = confusion(sub, threshold)
        out[src] = {"n": len(sub), "caught": c["tp"], "missed": c["fn"], "false_blocks": c["fp"],
                    "rate": c["recall"] if sub[0].label == 1 else 1 - c["fpr"]}
    return out


# ---------------------------------------------------------------- persistence
def save_results(results: list[Result], path: Path) -> None:
    with path.open("w") as f:
        for r in results:
            f.write(json.dumps(asdict(r)) + "\n")


def load_results(path: Path) -> list[Result]:
    return [Result(**json.loads(l)) for l in path.read_text().splitlines() if l.strip()]


def diff_runs(old: list[Result], new: list[Result], threshold: int) -> dict:
    """What changed between two runs on the same URLs — the shadow-mode question."""
    o = {r.url: r for r in old}
    flips_up, flips_down = [], []
    for r in new:
        p = o.get(r.url)
        if not p:
            continue
        was, now = p.score >= threshold, r.score >= threshold
        if now and not was:
            flips_up.append({"url": r.url, "label": r.label, "from": p.score, "to": r.score})
        elif was and not now:
            flips_down.append({"url": r.url, "label": r.label, "from": p.score, "to": r.score})
    return {"newly_blocked": flips_up, "newly_allowed": flips_down,
            "new_false_blocks": sum(1 for f in flips_up if f["label"] == 0),
            "new_misses": sum(1 for f in flips_down if f["label"] == 1)}
