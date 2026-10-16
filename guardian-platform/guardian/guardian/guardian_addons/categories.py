"""Category blocking: ads and trackers, and adult content, for the whole household.

These are choices, not detections, so they work differently from scam filtering:

  - a switched-on category blocks even in shadow mode
  - a blocked lookup is answered quietly: no hold, no alert, not counted as a threat stopped
  - only a daily count per category is kept, never which site: what a household's adult filter
    caught is nobody's business, including the admin's
  - a household-wide "allow" override (admin panel, or POST /api/overrides) always wins, which is the
    one-tap unblock for an ad list that broke a checkout page

Lists (MIT licensed, https://github.com/StevenBlack/hosts), downloaded daily on each node:
    ads     the unified hosts file: ad, tracker and malware hosts
    adult   alternates/porn-only
    gaming_scams   bundled (guardian_features/data/gaming_scams.txt, no download): free-robux / v-bucks
                   generator / free-skin / skin-gambling bait, plus a hostname pattern; switched on when a
                   child's phone is set up (guardian_features.kids)

An entry blocks itself and its subdomains. Entries that would take out a whole shared platform
(blogspot.com, github.io...) or a core service only match exactly.

Which categories are on replicates between nodes (last change wins). The lists themselves do not.

    GET  /api/admin/categories
    POST /api/admin/categories/{key}          {enabled}
    POST /api/admin/categories/{key}/refresh
    GET  /api/admin/categories/test?domain=
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel

from .. import domains

log = logging.getLogger("guardian.categories")

GAMING_SCAMS_FILE = Path(__file__).resolve().parent.parent / "guardian_features" / "data" / "gaming_scams.txt"
GAMING_SCAMS_RE = re.compile(r"free-?robux|robux-?(gen|free|hack)|v-?bucks-?(free|gen)|free-?v-?bucks|free-?primogems|"
                             r"skinswap|fortnite-?free|free-?skins?(?![a-z])", re.I)

TV_SCAMS_FILE = Path(__file__).resolve().parent.parent / "guardian_features" / "data" / "tv_scams.txt"
TV_SCAMS_RE = re.compile(r"(roku|firetv|fire-tv|netflix|hulu|disney)[a-z0-9.-]*(activate|renew|billing|support)", re.I)

CATEGORIES: dict[str, dict] = {
    "ads": {"label": "Ads and trackers", "url": "https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts",
            "note": "Ad networks, trackers and known malware hosts. Ads are a common way fake virus warnings and fake support pages arrive."},
    "adult": {"label": "Adult content", "url": "https://raw.githubusercontent.com/StevenBlack/hosts/master/alternates/porn-only/hosts",
              "note": "Pornography and adult sites."},
    "gaming_scams": {"label": "Gaming scams (kids)", "url": None, "file": GAMING_SCAMS_FILE, "regex": GAMING_SCAMS_RE,
                     "note": "'Free Robux', 'free V-Bucks', free-skin and skin-gambling sites that take a child's login or a parent's card. "
                             "Comes on when a child's phone is set up."},
    "tv_scams": {"label": "Streaming TV scams", "url": None, "file": TV_SCAMS_FILE, "regex": TV_SCAMS_RE, "default_on": True,
                 "note": "Fake 'subscription renewal', 'activation code' and 'billing problem' pages for Roku, Fire TV, "
                         "Netflix, Hulu and Disney+. On by default."},
}
REFRESH_S = 24 * 3600
MAX_BYTES = 20 * 1024 * 1024
MIN_ENTRIES = 1000               # a truncated or error download never replaces a good list
# never a wildcard: blocking one of these as a parent would take out far more than the list meant to
NO_WILDCARD = domains.SHARED_HOSTING | {
    "google.com", "youtube.com", "gstatic.com", "googleapis.com", "apple.com", "icloud.com", "microsoft.com", "live.com",
    "windowsupdate.com", "amazon.com", "amazonaws.com", "cloudfront.net", "akamaihd.net", "akamaized.net", "fastly.net",
    "cloudflare.com", "facebook.com", "fbcdn.net", "instagram.com", "whatsapp.com", "netflix.com", "paypal.com",
    "github.com", "githubusercontent.com", "tailscale.com", "ui.com", "ubnt.com", "reddit.com", "twitter.com", "x.com",
    "tiktok.com", "blogspot.com", "wordpress.com", "tumblr.com", "medium.com", "azurewebsites.net", "herokuapp.com",
}
# what the node itself needs to work
ESSENTIAL = {"raw.githubusercontent.com", "api.ui.com", "controlplane.tailscale.com", "login.tailscale.com", "log.tailscale.io"}
_HOST = re.compile(r"^(?=.{1,253}$)[a-z0-9_]([a-z0-9_-]{0,62}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,62}[a-z0-9_])?)+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS category_daily (day TEXT NOT NULL, category TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (day, category));
CREATE TABLE IF NOT EXISTS category_state (category TEXT PRIMARY KEY, enabled INTEGER NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS list_pins (url TEXT PRIMARY KEY, sha256 TEXT NOT NULL, entries INTEGER NOT NULL,
    ts REAL NOT NULL, refused INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '');
"""
# #31: a downloaded list is refused (the previous copy is kept) when its hash changed AND either its entry
# count fell by more than this fraction or it now contains a host the node itself must reach.
PIN_DROP_FRACTION = 0.30


def list_sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()


def contains_essential(text: str) -> list[str]:
    """Essential hosts present in a raw list (before parse_list drops them) — a poisoned list trying to
    blackhole the node's own lifelines."""
    hit = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if not line:
            continue
        parts = line.split()
        host = (parts[1] if len(parts) >= 2 and parts[0] in ("0.0.0.0", "127.0.0.1", "::", "::1") else parts[0]).rstrip(".")
        if host in ESSENTIAL:
            hit.append(host)
    return hit


class ToggleBody(BaseModel):
    enabled: bool


def parse_list(text: str) -> tuple[set[str], set[str]]:
    """(wildcard entries, exact-only entries) from a hosts file or a plain domain list."""
    wild, exact = set(), set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if not line:
            continue
        parts = line.split()
        host = parts[1] if len(parts) >= 2 and parts[0] in ("0.0.0.0", "127.0.0.1", "::", "::1") else parts[0]
        host = host.rstrip(".")
        if host in ("localhost", "localhost.localdomain", "local", "broadcasthost", "0.0.0.0") or not _HOST.match(host):
            continue
        if host in ESSENTIAL:
            continue
        (exact if host in NO_WILDCARD else wild).add(host)
    return wild, exact


class CategoryStore:
    def __init__(self, conn: sqlite3.Connection, data_dir: Path, http_factory: Callable[[], httpx.AsyncClient] | None = None):
        self.conn = conn
        self.dir = Path(data_dir) / "feeds"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.http_factory = http_factory or (lambda: httpx.AsyncClient(follow_redirects=True, timeout=60))
        self.lists: dict[str, tuple[set[str], set[str]]] = {k: (set(), set()) for k in CATEGORIES}
        self.info: dict[str, dict] = {k: {"updated": 0.0, "entries": 0, "error": ""} for k in CATEGORIES}
        self._pending: dict[str, int] = {}
        conn.executescript(SCHEMA)
        conn.commit()
        self.enabled: set[str] = set()
        self._load_state()
        for k in CATEGORIES:
            self._load_file(k)

    # ------------------------------------------------------------ state
    def _load_state(self) -> None:
        rows = {c: bool(e) for c, e in self.conn.execute("SELECT category, enabled FROM category_state").fetchall() if c in CATEGORIES}
        # default-on categories (e.g. tv_scams) start enabled until the household explicitly turns them off,
        # which writes an enabled=0 row that then wins.
        self.enabled = {k for k, c in CATEGORIES.items() if c.get("default_on") and k not in rows}
        self.enabled |= {c for c, on in rows.items() if on}

    def set_enabled(self, key: str, on: bool, ts: float | None = None) -> None:
        self.conn.execute("INSERT INTO category_state(category, enabled, ts) VALUES (?,?,?) ON CONFLICT(category) DO UPDATE SET "
                          "enabled=excluded.enabled, ts=excluded.ts", (key, int(on), ts or time.time()))
        self.conn.commit()
        self._load_state()

    # ------------------------------------------------------------ pins (#31)
    def pin_get(self, url: str) -> dict | None:
        r = self.conn.execute("SELECT url, sha256, entries, ts, refused, reason FROM list_pins WHERE url=?", (url,)).fetchone()
        return dict(zip(("url", "sha256", "entries", "ts", "refused", "reason"), r)) if r else None

    def pin_set(self, url: str, sha256: str, entries: int, refused: int = 0, reason: str = "") -> None:
        self.conn.execute("INSERT INTO list_pins(url, sha256, entries, ts, refused, reason) VALUES (?,?,?,?,?,?) "
                          "ON CONFLICT(url) DO UPDATE SET sha256=excluded.sha256, entries=excluded.entries, "
                          "ts=excluded.ts, refused=excluded.refused, reason=excluded.reason",
                          (url, sha256, entries, time.time(), refused, reason))
        self.conn.commit()

    # ------------------------------------------------------------ lists
    def _path(self, key: str) -> Path:
        return self.dir / f"category_{key}.txt"

    def _load_file(self, key: str) -> None:
        p = self._path(key)
        if not p.exists() and CATEGORIES[key].get("file"):
            p = Path(CATEGORIES[key]["file"])                  # bundled list: nothing downloaded, nothing to download
        if p.exists():
            self.lists[key] = parse_list(p.read_text(encoding="utf-8", errors="ignore"))
            self.info[key].update(updated=p.stat().st_mtime, entries=sum(map(len, self.lists[key])))

    async def refresh(self, key: str) -> dict:
        url = CATEGORIES[key].get("url")
        if not url:                                              # bundled: re-read the file shipped with Guardian
            self._load_file(key)
            self.info[key]["error"] = ""
            return {"ok": True, "entries": self.info[key]["entries"]}
        try:
            async with self.http_factory() as c:
                r = await c.get(url)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            if len(r.content) > MAX_BYTES:
                raise RuntimeError("list is larger than expected")
            text = r.text
            wild, exact = parse_list(text)
            if len(wild) + len(exact) < MIN_ENTRIES:
                raise RuntimeError(f"only {len(wild) + len(exact)} entries; keeping the previous list")
        except Exception as exc:
            self.info[key]["error"] = (str(exc).splitlines() or ["download failed"])[0][:160]
            log.warning("category %s refresh failed: %s", key, self.info[key]["error"])
            return {"ok": False, "error": self.info[key]["error"]}
        # #31 hash-pin: refuse a changed list that lost most of its entries or now blackholes an essential host.
        count = len(wild) + len(exact)
        sha = list_sha(text)
        pin = self.pin_get(url)
        if pin and pin["sha256"] != sha:
            essential = contains_essential(text)
            dropped = count < pin["entries"] * (1 - PIN_DROP_FRACTION)
            if essential or dropped:
                reason = (f"contains hosts the node needs ({', '.join(essential[:3])})" if essential
                          else f"entry count fell from {pin['entries']} to {count}")
                log.warning("category %s list REFUSED and previous copy kept: %s", key, reason)
                self.pin_set(url, pin["sha256"], pin["entries"], refused=1, reason=reason)
                self.info[key]["error"] = "update refused (kept the previous list): " + reason
                return {"ok": False, "refused": True, "error": reason}
        tmp = self._path(key).with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self._path(key))
        self.lists[key] = (wild, exact)
        self.info[key].update(updated=time.time(), entries=count, error="")
        self.pin_set(url, sha, count)
        return {"ok": True, "entries": count}

    def match(self, host: str) -> str | None:
        """The first switched-on category that lists this host (or a parent of it), or None."""
        if not self.enabled:
            return None
        host = host.rstrip(".").lower()
        reg = domains.registered_domain(host) or host
        chain = domains.parents(host, reg)
        for key in CATEGORIES:
            if key not in self.enabled:
                continue
            wild, exact = self.lists[key]
            if host in exact or any(c in wild for c in chain):
                return key
            rx = CATEGORIES[key].get("regex")
            if rx is not None and rx.search(host):
                return key
        return None

    # ------------------------------------------------------------ counts
    def count(self, key: str) -> None:
        self._pending[key] = self._pending.get(key, 0) + 1

    def flush(self) -> None:
        pending, self._pending = self._pending, {}
        if not pending:
            return
        day = time.strftime("%Y-%m-%d")
        for k, n in pending.items():
            self.conn.execute("INSERT INTO category_daily(day, category, n) VALUES (?,?,?) ON CONFLICT(day, category) DO UPDATE SET n=n+?",
                              (day, k, n, n))
        self.conn.commit()

    def totals(self, days: int = 7) -> dict[str, int]:
        self.flush()
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - (days - 1) * 86400))
        out = {k: 0 for k in CATEGORIES}
        for k, n in self.conn.execute("SELECT category, SUM(n) FROM category_daily WHERE day>=? GROUP BY category", (since,)).fetchall():
            if k in out:
                out[k] = n
        return out

    def view(self) -> list[dict]:
        t = self.totals()
        out = []
        for k, c in CATEGORIES.items():
            pin = self.pin_get(c["url"]) if c.get("url") else None
            out.append({"key": k, "label": c["label"], "note": c["note"], "enabled": k in self.enabled,
                        "entries": self.info[k]["entries"], "updated": self.info[k]["updated"],
                        "error": self.info[k]["error"], "blocked_7d": t[k],
                        "source": c.get("url") or "bundled with Guardian",
                        "pin": ({"sha256": pin["sha256"][:16], "entries": pin["entries"], "ts": pin["ts"],
                                 "refused": bool(pin["refused"]), "reason": pin["reason"]} if pin else None)})
        return out

    # ------------------------------------------------------------ replication
    def export(self) -> list[dict]:
        return [{"category": c, "enabled": bool(e), "ts": ts} for c, e, ts in self.conn.execute("SELECT category, enabled, ts FROM category_state").fetchall()]

    def import_(self, rows: Any) -> int:
        n = 0
        for r in (rows if isinstance(rows, list) else [])[:20]:
            if not isinstance(r, dict) or r.get("category") not in CATEGORIES:
                continue
            try:
                ts = float(r.get("ts", 0))
            except (TypeError, ValueError):
                continue
            local = self.conn.execute("SELECT ts FROM category_state WHERE category=?", (r["category"],)).fetchone()
            if ts > time.time() + 300 or (local and local[0] >= ts):
                continue
            self.set_enabled(r["category"], bool(r.get("enabled")), ts)
            n += 1
        return n


def mount_categories(app: FastAPI, *, conn: sqlite3.Connection, settings, require_auth: Callable) -> CategoryStore:
    store = CategoryStore(conn, Path(settings.data_dir))
    app.state.categories = store
    r = APIRouter(prefix="/api/admin/categories", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    def _key(key: str) -> str:
        if key not in CATEGORIES:
            raise HTTPException(404, "No such category")
        return key

    @r.get("")
    def view():
        return {"categories": store.view()}

    @r.get("/test")
    def test(domain: str = Query(min_length=3, max_length=253)):
        host = domains.normalize(domain.split("//")[-1].split("/")[0])
        listed = [k for k in CATEGORIES if host in store.lists[k][1] or any(c in store.lists[k][0] for c in domains.parents(host, domains.registered_domain(host) or host))]
        return {"domain": host, "listed_in": listed, "blocked_by": store.match(host)}

    @r.post("/{key}")
    async def toggle(key: str, body: ToggleBody):
        key = _key(key)
        store.set_enabled(key, body.enabled)
        if body.enabled and not store.info[key]["entries"] and not getattr(settings, "offline", False):
            await store.refresh(key)
        return {"ok": True, "categories": store.view()}

    @r.post("/{key}/refresh")
    async def refresh(key: str):
        return await store.refresh(_key(key))

    app.include_router(r)

    if not getattr(settings, "offline", False):
        @app.on_event("startup")
        async def _loop():
            async def run():
                await asyncio.sleep(30)
                while True:
                    for k in CATEGORIES:
                        if k in store.enabled and CATEGORIES[k].get("url") and time.time() - store.info[k]["updated"] > REFRESH_S - 600:
                            await store.refresh(k)
                    await asyncio.sleep(3600)

            async def flush():
                while True:
                    await asyncio.sleep(60)
                    try:
                        store.flush()
                    except Exception:
                        log.exception("category counts flush failed")
            asyncio.create_task(run())
            asyncio.create_task(flush())
    return store
