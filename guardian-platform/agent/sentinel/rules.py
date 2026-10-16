"""Hard rules + site categories.

Hard rules fire regardless of what is normal for this person:
    H1  remote-control tool started (anything matching REMOTE_TOOLS)             -> open a session
    H2  ...and it is unsigned / renamed                                          -> +, capture candidate
    H3  ...and it was spawned by a browser                                       -> +
    H4  bank / payment site opened while a remote tool is running                -> danger, notify
    H5  remote-control installer downloaded                                      -> open a session
    H6  fake alert page (virus / locked / call now) in a browser window title    -> open a session
    H7  search for a support number followed by a call-ish sequence              -> open a session
    H8  crypto address on the clipboard while a session is open                  -> +
    H8s clipboard swapped to a different address / number within 2 s (#15)       -> open a session
    H9  new certificate on a brand-like domain (server verdict says so)          -> handled server-side

Anomaly events from the baseline add context to an open session; alone, only a *high* anomaly
(unsigned never-seen program) opens one. That is what keeps the agent quiet on a normal day.
"""
from __future__ import annotations

import re

from guardian import domains
from guardian.heuristics import BRANDS
from guardian.guardian_addons.attackshape import REMOTE_TOOLS

_BANK = {"chase", "wellsfargo", "bankofamerica", "citibank", "capitalone", "usbank", "regions", "truist", "redstone"}
_CRYPTO = {"coinbase", "binance"}
_PAY = {"paypal", "venmo", "zelle", "cashapp"}
_GIFT = {"amazon", "walmart", "bestbuy", "costco"}     # gift-card purchase pages live here
_REMOTE = {"anydesk", "teamviewer"}
_BROWSER_PROCS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "chrome", "msedge", "firefox", "brave", "safari"}
_BANK_WORDS = re.compile(r"(?i)\b(bank|creditunion|credit-union|fcu|\.cu\b|banking|onlinebanking)\b")
_GIFT_PATH = re.compile(r"(?i)gift[\s\-]?card|giftcards|egift")
_CRYPTO_PATH = re.compile(r"(?i)\b(bitcoin|btc|crypto|wallet|kraken|coinbase|binance|blockchain)\b")

_OFFICIAL_CAT: dict[str, str] = {}
for _brand, _doms in BRANDS.items():
    cat = ("bank" if _brand in _BANK else "crypto" if _brand in _CRYPTO else "payment" if _brand in _PAY
           else "remote" if _brand in _REMOTE else None)
    if cat:
        for d in _doms:
            _OFFICIAL_CAT[d] = cat


def categorize(domain: str, url: str = "") -> str | None:
    """bank | crypto | payment | gift | remote | None. Unknown sites stay None — the server's verdict
    is what says 'phish'; this is only about *where money lives*."""
    reg = domains.registered_domain(domain or "")
    if not reg:
        return None
    if reg in _OFFICIAL_CAT:
        cat = _OFFICIAL_CAT[reg]
        if cat is None:
            return None
        return cat
    brand = reg.split(".")[0]
    if brand in _GIFT and _GIFT_PATH.search(url or ""):
        return "gift"
    if _BANK_WORDS.search(reg) or reg.endswith((".bank",)):
        return "bank"
    if _CRYPTO_PATH.search(reg) or (url and _CRYPTO_PATH.search(url) and "/" in url):
        return "crypto"
    return None


class RuleState:
    """Rolling state for the rule engine (per agent, not per session)."""

    def __init__(self, baseline):
        self.baseline = baseline
        self.remote_pids: dict[int, dict] = {}     # pid -> process event
        self.last_search: float | None = None
        self.last_download: float | None = None

    def remote_active(self) -> bool:
        return bool(self.remote_pids)

    def note_exit(self, pid: int) -> None:
        self.remote_pids.pop(pid, None)

    def evaluate(self, ev: dict) -> tuple[list[dict], str | None]:
        """Returns (events to record, trigger) where trigger is 'open' | 'danger' | None."""
        k = ev.get("kind")
        out: list[dict] = []
        trigger: str | None = None

        if k == "process":
            name = f"{ev.get('name', '')} {ev.get('path', '')}"
            if REMOTE_TOOLS.search(name):
                self.remote_pids[ev.get("pid", 0)] = ev
                usual = self.baseline.usual_remote_tool(ev.get("name", ""))
                out.append({**ev, "rule": "H1", "usual": usual})
                trigger = "open" if not usual else None
                if ev.get("signed") is False:
                    out.append({"t": ev["t"], "kind": "remote_session", "tool": ev.get("name", ""), "state": "start",
                                "rule": "H2", "unsigned": True})
                    trigger = "open"
                if (ev.get("parent") or "") in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "chrome", "msedge", "firefox", "safari"):
                    out[0]["rule"] = "H1+H3"
                    trigger = "open"
            elif ev.get("signed") is False and (ev.get("parent") or "") in ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "chrome", "msedge", "firefox"):
                out.append({**ev, "rule": "unsigned_from_browser"})
                trigger = trigger or "open"
        elif k == "download":
            if REMOTE_TOOLS.search(ev.get("name", "")):
                out.append({**ev, "rule": "H5"})
                trigger = "open"
            self.last_download = ev["t"]
        elif k == "nav":
            cat = categorize(ev.get("domain", ""), ev.get("url", ""))
            ev = {**ev, "category": cat}
            out.append(ev)
            if cat in ("bank", "payment", "crypto", "gift") and self.remote_active():
                out.append({"t": ev["t"], "kind": "nav", "domain": ev["domain"], "category": cat, "rule": "H4"})
                trigger = "danger"
        elif k == "search":
            if re.search(r"(?i)\b(support|customer service|helpline|phone number|contact number|refund|cancel)\b", ev.get("query", "")):
                out.append({**ev, "rule": "H7"})
                self.last_search = ev["t"]
                # A support-flavoured search alone is a normal day ("cancel netflix"). It only opens a
                # session when a remote tool is already live; otherwise it waits in the recent-events
                # buffer and is included if a download or remote tool follows.
                if self.remote_active():
                    trigger = "open"
            else:
                out.append(ev)
        elif k == "window":
            title = ev.get("title", "")
            if re.search(r"(?i)(virus|infected|locked|call (now|immediately|microsoft|apple)|error code|security alert|your (computer|pc) (is|has))", title):
                out.append({**ev, "rule": "H6"})
                trigger = "open"
            elif REMOTE_TOOLS.search(title):
                out.append({**ev, "rule": "H1w"})
                # The tool's *own* window (a renamed exe the process rule missed) opens a session; a
                # browser tab about AnyDesk, or a window whose owner we could not read, does not.
                proc = (ev.get("process") or "").lower()
                tool = REMOTE_TOOLS.search(title).group(1).lower()
                if proc and proc != "browser" and proc not in _BROWSER_PROCS and not self.baseline.usual_remote_tool(proc):
                    if not any(tool in (p.get("name") or "") for p in self.remote_pids.values()):
                        trigger = "open"
        elif k == "clipboard":
            if ev.get("kind2") == "crypto":
                out.append({**ev, "rule": "H8"})
        elif k == "clipboard_swap":
            out.append({"t": ev["t"], "kind": "clipboard", "kind2": ev.get("class"), "swap": True, "rule": "H8s"})
            trigger = "open"
        elif k == "field_focus":
            out.append(ev)
        elif k == "anomaly":
            out.append(ev)
            if ev.get("severity") == "high":
                trigger = "open"
        return out, trigger

    def capture_candidate(self, ev: dict) -> str | None:
        """Window-title substring to capture, only for an unsigned/unknown remote tool the person
        does not normally use. Returns None for everything else."""
        if ev.get("kind") != "process" or not REMOTE_TOOLS.search(ev.get("name", "")):
            return None
        if self.baseline.usual_remote_tool(ev.get("name", "")):
            return None
        if ev.get("signed") is False or ev.get("signer") is None:
            m = REMOTE_TOOLS.search(ev.get("name", ""))
            return m.group(1) if m else None
        return None
