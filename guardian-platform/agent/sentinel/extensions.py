"""#14 browser-extension audit (PC side).

The extension lists what is installed (`chrome.management.getAll()`, weekly and on every new install)
and posts `{kind: "extensions", items: [{id, name, perms, installType, enabled}]}` to the loopback feed.
The sentinel scores each item here — rules, the same ones the extension uses for its own badge — and
reports only the risky ones as `POST /api/f/computers/event {kind: "extension_risky", tool: <name>}`,
once per extension per week. The names of benign extensions never leave the PC.

Scoring (points):  <all_urls> / every-site host pattern 2 · webRequest 1 · tabs + scripting 1 ·
nativeMessaging 2 · installType development or sideload 3.  Risky = sideloaded/unpacked with any
powerful permission, or 4+ points. A disabled extension is never risky.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("sentinel.extensions")

REPORT_AGAIN_S = 7 * 24 * 3600
_EVERY_SITE = re.compile(r"^(<all_urls>|\*://\*/\*|https?://\*/\*|file:///\*)$")


def risk_of(item: dict) -> tuple[int, list[str]]:
    """(points, plain-words reasons) for one installed extension."""
    perms = {str(p) for p in (item.get("perms") or [])}
    reasons: list[str] = []
    points = 0
    if any(_EVERY_SITE.match(p) for p in perms):
        points += 2
        reasons.append("can read and change every site you visit")
    if perms & {"webRequest", "webRequestBlocking", "declarativeNetRequestWithHostAccess"}:
        points += 1
        reasons.append("can watch or alter web traffic")
    if "tabs" in perms and "scripting" in perms:
        points += 1
        reasons.append("can run its own code in your open tabs")
    if "nativeMessaging" in perms:
        points += 2
        reasons.append("can talk to programs installed on this computer")
    if str(item.get("installType", "")) in ("development", "sideload"):
        points += 3
        reasons.append("was not installed from the browser's own store")
    return points, reasons


def is_risky(item: dict) -> bool:
    if item.get("enabled") is False:
        return False
    points, reasons = risk_of(item)
    sideloaded = str(item.get("installType", "")) in ("development", "sideload")
    return (sideloaded and len(reasons) > 1) or points >= 4


class ExtensionAudit:
    """Turns an 'extensions' feed event into reports, remembering (on disk) what was reported when."""

    def __init__(self, path: Path, report):
        self.path = Path(path)
        self.report = report                 # callable(kind, tool) -> reply | None  (Agent.report)
        self.seen: dict[str, float] = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            self.seen = {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            self.seen = {}

    def handle(self, ev: dict, now: float | None = None) -> list[str]:
        """Report every risky extension not reported in the last week. Returns the names reported."""
        now = now or float(ev.get("t", time.time()))
        items = [i for i in (ev.get("items") or []) if isinstance(i, dict)]
        risky = [i for i in items if is_risky(i)]
        log.info("extension audit: %d installed, %d risky", len(items), len(risky))
        reported = []
        for it in risky:
            key = str(it.get("id") or it.get("name") or "")
            name = str(it.get("name") or "an unknown extension")[:60]
            if not key or now - self.seen.get(key, 0) < REPORT_AGAIN_S:
                continue
            self.seen[key] = now
            _, reasons = risk_of(it)
            log.warning("risky browser extension: %s (%s)", name, "; ".join(reasons))
            self.report("extension_risky", name)
            reported.append(name)
        if reported:
            self._save()
        return reported

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            cutoff = max(self.seen.values(), default=0.0) - 2 * REPORT_AGAIN_S
            self.path.write_text(json.dumps({k: v for k, v in self.seen.items() if v > cutoff}), encoding="utf-8")
        except OSError:
            pass
