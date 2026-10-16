"""Early warnings: follow the places that report new scams first, and learn from them.

Each node reads public feeds on its own schedule and keeps, per item, a headline, the link, the date,
a short redacted excerpt and topic tags. Nothing else is stored: no authors, no full articles. For
community posts not even the excerpt is kept: headline and link only.

    tier        source                                      why it is here
    official    FTC consumer alerts                         plain-language warnings, usually first
                FTC consumer-protection actions             who was caught doing what
                FBI IC3 public service announcements        new schemes reported to the FBI
                FBI national press releases (scam-related)  filtered by topic
    news        KrebsOnSecurity, BleepingComputer,          security reporting, filtered to scam topics
                Malwarebytes Labs, Snopes
    community   Reddit r/Scams, r/phishing (new posts)      victims describing what a scammer just said or sent

What it feeds
    * /admin -> Early warnings: latest items, by source and topic, and what is trending this week
    * tactics training: on the mining node the AI reads new items and proposes phrases scammers say,
      which wait for human review like every other proposal (tactics.py)
    * phones: GET /api/watch/latest returns the latest official warnings for the app's Protect tab

Not connected, on purpose: BBB Scam Tracker (no feed, terms forbid scraping), FCC consumer alerts,
Scamwatch (AU) and Action Fraud (UK) refuse automated readers, AARP has no working feed.

[LICENSE-REVIEW] Community sources (Reddit) are read through their public feeds with an honest
User-Agent at a low rate, which is fine for personal use. Reddit's terms require a data agreement for
commercial use, so community sources only run when WATCH_COMMUNITY=1 and must be reviewed (or
licensed) before this is packaged for sale. tools/testing_phase.py lists this marker.
"""
from __future__ import annotations

import asyncio
import email.utils
import html as htmllib
import json
import logging
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from typing import Callable

import httpx
from pydantic import BaseModel

from .redact import redact

log = logging.getLogger("guardian.watch")

UA = "GuardianSecurityCenter/1.0 (home scam protection; feed reader, low rate)"
MAX_FEED_BYTES = 3 * 1024 * 1024
RETENTION_DAYS = 90
EXCERPT = {"official": 600, "news": 300, "community": 300}

SOURCES: dict[str, dict] = {
    "ftc_alerts": {"label": "FTC consumer alerts", "tier": "official", "every_min": 60, "filter": False,
                   "url": "https://consumer.ftc.gov/blog/gd-rss.xml"},
    "ftc_actions": {"label": "FTC consumer-protection actions", "tier": "official", "every_min": 240, "filter": True,
                    "url": "https://www.ftc.gov/feeds/press-release-consumer-protection.xml"},
    "ic3_psa": {"label": "FBI IC3 public service announcements", "tier": "official", "every_min": 180, "filter": False,
                "url": "https://www.ic3.gov/PSA/RSS"},
    "fbi_press": {"label": "FBI press releases (scam-related)", "tier": "official", "every_min": 360, "filter": True,
                  "url": "https://www.fbi.gov/feeds/national-press-releases/rss.xml"},
    "krebs": {"label": "KrebsOnSecurity", "tier": "news", "every_min": 240, "filter": True,
              "url": "https://krebsonsecurity.com/feed/"},
    "bleeping": {"label": "BleepingComputer", "tier": "news", "every_min": 120, "filter": True,
                 "url": "https://www.bleepingcomputer.com/feed/"},
    "malwarebytes": {"label": "Malwarebytes Labs", "tier": "news", "every_min": 240, "filter": True,
                     "url": "https://www.malwarebytes.com/blog/feed/index.xml"},
    "snopes": {"label": "Snopes", "tier": "news", "every_min": 360, "filter": True,
               "url": "https://www.snopes.com/feed/"},
    # [LICENSE-REVIEW] community forums: personal use only until a data agreement exists (see module docstring)
    "reddit_scams": {"label": "Reddit r/Scams (new posts)", "tier": "community", "every_min": 45, "filter": False,
                     "url": "https://www.reddit.com/r/Scams/new/.rss?limit=25"},
    "reddit_phishing": {"label": "Reddit r/phishing (new posts)", "tier": "community", "every_min": 90, "filter": False,
                        "url": "https://www.reddit.com/r/phishing/new/.rss?limit=25"},
}

# What counts as scam-related for the filtered sources, and the topic tags shown as "trending"
TOPICS: dict[str, re.Pattern] = {
    "Government impersonation": re.compile(r"(?i)\b(irs|social security|medicare|government (impersonat|impost)|law enforcement impersonat|"
                                           r"impersonating (law enforcement|government|federal|police|officials?)|jury duty|arrest warrant|customs)\b"),
    "Bank and payment impersonation": re.compile(r"(?i)\b(bank (impersonat|impost|fraud)|fraud department|zelle|venmo|cash ?app|wire (fraud|transfer)|"
                                                 r"account takeover|credit union)\b"),
    "Tech support and remote access": re.compile(r"(?i)\b(tech(nical)? support|remote (access|desktop|control)|anydesk|teamviewer|geek squad|"
                                                 r"fake (virus|antivirus)|pop-?up)\b"),
    "Gift cards": re.compile(r"(?i)\bgift ?cards?\b"),
    "Crypto and investment": re.compile(r"(?i)\b(crypto(currency)?|bitcoin|pig.?butchering|investment (scam|fraud|scheme)|ponzi|trading platform)\b"),
    "Romance": re.compile(r"(?i)\b(romance|dating|sweetheart|catfish)\w*"),
    "Family emergency and voice cloning": re.compile(r"(?i)\b(grandparent|family emergency|voice.?clon|deepfake|ai.?generated (voice|call)|kidnap)\w*"),
    "Delivery, toll and text scams": re.compile(r"(?i)\b(smishing|text (scam|message)|toll|unpaid toll|package|delivery|usps|fedex|ups)\b"),
    "Jobs and money mules": re.compile(r"(?i)\b(job (scam|offer)|work.from.home|task scam|money mule|reshipping|fake check|overpayment)\b"),
    "Phishing and account theft": re.compile(r"(?i)\b(phish\w*|credential|login page|one.?time (code|passcode)|otp|verification code|sim.?swap)\b"),
    "AI callers and deepfakes": re.compile(r"(?i)\b(ai[- ](voice|agent|caller|generated|powered)|voice.?clon\w*|deepfake\w*|synthetic voice|"
                                           r"chatbot|artificial intelligence)\b"),
    "Robocalls and spoofing": re.compile(r"(?i)\b(robocall\w*|spoof\w*|caller id|telemarket\w*|vishing)\b"),
    "Recovery and refund scams": re.compile(r"(?i)\b(recovery scam|refund scam|get your money back|fund recovery)\b"),
    "Older adults": re.compile(r"(?i)\b(older adults?|elder(ly)? (fraud|abuse|scam)|seniors?)\b"),
}
SCAM_WORDS = re.compile(r"(?i)\b(scam\w*|fraud\w*|phish\w*|impersonat\w*|impost[eo]r\w*|robocall\w*|swindl\w*|extort\w*|sextortion|con artist|"
                        r"spoof\w*|smishing|vishing|deepfake|money mule|ransom\w*)\b")

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_items (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    guid TEXT NOT NULL,
    tier TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL,
    published REAL NOT NULL,
    excerpt TEXT NOT NULL DEFAULT '',
    topics TEXT NOT NULL DEFAULT '[]',
    fetched_at REAL NOT NULL,
    mined_at REAL,
    UNIQUE(source, guid)
);
CREATE INDEX IF NOT EXISTS watch_published ON watch_items(published DESC);
"""


class ToggleBody(BaseModel):
    enabled: bool


def strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s or "")
    s = re.sub(r"(?is)<!--.*?-->", " ", s)
    s = htmllib.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"\s+([.,;:!?])", r"\1", " ".join(s.split()))
    s = re.sub(r"\s*(Read more\s*>?|submitted by\s+/u/\S+.*|\[link\].*|\[comments\].*)$", "", s).strip()
    return re.sub(r"(?<![\w/])/?u/[A-Za-z0-9_-]{2,}", "[user]", s)          # forum usernames never leave this function


def parse_date(s: str | None) -> float | None:
    s = (s or "").strip()
    if not s:
        return None
    try:                                                    # Atom / ISO 8601
        return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")) if "T" in s[:11] else _rfc(s)
    except ValueError:
        return _rfc(s)


def _rfc(s: str) -> float | None:
    try:                                                    # RSS: RFC 822, also with "-04:00" style zones
        return email.utils.parsedate_to_datetime(re.sub(r"([+-]\d\d):(\d\d)$", r"\1\2", s)).timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    m = re.match(r"([A-Z][a-z]+ \d{1,2}, \d{4})", s)        # "September 28, 2026 | 12:41PM"
    if m:
        try:
            return time.mktime(time.strptime(m.group(1), "%B %d, %Y"))
        except ValueError:
            return None
    return None


def parse_feed(data: bytes) -> list[dict]:
    """RSS 2.0 or Atom -> [{guid, title, link, published, body}]. DOCTYPE / entity declarations are refused."""
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("feed too large")
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise ValueError("feed declares a DOCTYPE or entities; refused")
    root = ET.fromstring(data)
    local = lambda el: el.tag.rsplit("}", 1)[-1].lower()

    def child(el, *names):
        for c in el:
            if local(c) in names:
                return c
        return None

    out = []
    for el in root.iter():
        if local(el) not in ("item", "entry"):
            continue
        title = child(el, "title")
        link_el = child(el, "link")
        link = ((link_el.get("href") or link_el.text or "") if link_el is not None else "").strip()
        guid_el = child(el, "guid", "id")
        body_el = child(el, "encoded", "content", "description", "summary")
        date_el = child(el, "pubdate", "published", "updated", "date")
        t = strip_html(title.text or "") if title is not None else ""
        if not t or not link.startswith("http"):
            continue
        out.append({"guid": ((guid_el.text or "").strip() if guid_el is not None else "") or link, "title": t[:300], "link": link[:500],
                    "published": parse_date(date_el.text if date_el is not None else None),
                    "body": strip_html("".join(body_el.itertext()) if body_el is not None else "")})
    return out


def topics_for(text: str) -> list[str]:
    return [name for name, rx in TOPICS.items() if rx.search(text)]


class WatchStore:
    def __init__(self, conn: sqlite3.Connection, kv_get: Callable, kv_set: Callable, http_factory: Callable[[], httpx.AsyncClient]):
        self.conn, self.kv_get, self.kv_set, self.http_factory = conn, kv_get, kv_set, http_factory
        conn.executescript(SCHEMA)
        conn.commit()
        self.running: set[str] = set()
        self.bodies: dict[int, str] = {}      # item id -> redacted full text, in memory only, until mined

    @staticmethod
    def community_enabled() -> bool:
        return os.environ.get("WATCH_COMMUNITY", "0") == "1"       # [LICENSE-REVIEW]

    def state(self, source: str) -> dict:
        try:
            return json.loads(self.kv_get(f"watch:{source}") or "{}")
        except ValueError:
            return {}

    def _save_state(self, source: str, **kw) -> None:
        st = self.state(source)
        st.update(kw)
        self.kv_set(f"watch:{source}", json.dumps(st))

    def allowed(self, source: str) -> bool:
        return SOURCES[source]["tier"] != "community" or self.community_enabled()

    def due(self, source: str) -> bool:
        st = self.state(source)
        return (self.allowed(source) and st.get("enabled", True)
                and time.time() - float(st.get("last_run") or 0) >= SOURCES[source]["every_min"] * 60)

    async def fetch(self, source: str) -> dict:
        meta = SOURCES[source]
        async with self.http_factory() as http:
            r = await http.get(meta["url"], headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, text/xml"},
                               timeout=45, follow_redirects=True)
        if r.status_code == 429:
            return {"added": 0, "note": "rate limited by the site; will try again later"}
        r.raise_for_status()
        added = kept = 0
        now = time.time()
        for it in parse_feed(r.content):
            text = it["title"] + " " + it["body"]
            if meta["filter"] and not SCAM_WORDS.search(text):
                continue
            kept += 1
            body = redact(it["body"]).text                 # names, numbers, codes are stripped before anything is kept
            # community posts are personal accounts: only the headline and link are stored; the body is held in
            # memory for one reading by the phrase miner and then dropped
            limit = EXCERPT[meta["tier"]]
            excerpt = "" if meta["tier"] == "community" else (body if len(body) <= limit else body[:limit].rsplit(" ", 1)[0] + "…")
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO watch_items(source, guid, tier, title, link, published, excerpt, topics, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (source, it["guid"][:300], meta["tier"], redact(it["title"]).text, it["link"], min(it["published"] or now, now),
                 excerpt, json.dumps(topics_for(text)), now))
            if cur.rowcount:
                added += 1
                self.bodies[cur.lastrowid] = (redact(it["title"]).text + "\n" + body)[:6000]
        self.conn.commit()
        while len(self.bodies) > 400:                       # bounded: unmined text is dropped oldest first
            self.bodies.pop(next(iter(self.bodies)))
        return {"added": added, "kept": kept}

    async def run(self, source: str) -> dict:
        if source not in SOURCES:
            raise KeyError(source)
        if not self.allowed(source):
            return {"ok": False, "note": "community sources are off on this node (WATCH_COMMUNITY=1 turns them on)"}
        if source in self.running:
            return {"ok": False, "note": "already running"}
        self.running.add(source)
        try:
            res, ok = await self.fetch(source), True
        except (httpx.HTTPError, ValueError, ET.ParseError, sqlite3.Error) as exc:
            res, ok = {"error": f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0][:140]}"}, False
            log.warning("watch %s failed: %s", source, res["error"])
        finally:
            self.running.discard(source)
        self._save_state(source, last_run=time.time(), ok=ok, result=res)
        return {"ok": ok, **res}

    # ------------------------------------------------------------ views
    def _row(self, r) -> dict:
        return {"id": r[0], "source": r[1], "label": SOURCES.get(r[1], {}).get("label", r[1]), "tier": r[2], "title": r[3], "link": r[4],
                "published": r[5], "excerpt": r[6], "topics": json.loads(r[7]), "mined": r[8] is not None}

    def items(self, limit: int = 60, tier: str | None = None, source: str | None = None, topic: str | None = None, days: int = 30) -> list[dict]:
        sql, args = "SELECT id, source, tier, title, link, published, excerpt, topics, mined_at FROM watch_items WHERE published>?", [time.time() - days * 86400]
        if tier:
            sql += " AND tier=?"; args.append(tier)
        if source:
            sql += " AND source=?"; args.append(source)
        if topic:
            sql += " AND topics LIKE ?"; args.append(f'%"{topic}"%')
        rows = self.conn.execute(sql + " ORDER BY published DESC LIMIT ?", (*args, limit)).fetchall()
        return [self._row(r) for r in rows]

    def find(self, terms: list[str], days: int = 8, tier: str | None = None, limit: int = 50) -> list[dict]:
        """Items whose headline (or stored excerpt) contains every term, case-insensitively — the profile-cloning
        watch (guardian_features.people) looks for a member's own name here. Community posts keep only a headline,
        so that is all a match can rest on."""
        terms = [t.lower() for t in terms if t and t.strip()]
        if not terms:
            return []
        out = []
        for it in self.items(400, tier=tier, days=days):
            hay = f"{it['title']} {it['excerpt']}".lower()
            if all(t in hay for t in terms):
                out.append(it)
                if len(out) >= limit:
                    break
        return out

    def trending(self) -> list[dict]:
        """Topic counts for the last 7 days against the 7 before, across every tier."""
        now = time.time()
        cur, prev = {}, {}
        for topics, published in self.conn.execute("SELECT topics, published FROM watch_items WHERE published>?", (now - 14 * 86400,)).fetchall():
            bucket = cur if published > now - 7 * 86400 else prev
            for t in json.loads(topics):
                bucket[t] = bucket.get(t, 0) + 1
        return sorted(({"topic": t, "this_week": cur.get(t, 0), "last_week": prev.get(t, 0)} for t in set(cur) | set(prev)),
                      key=lambda d: (-d["this_week"], -d["last_week"]))

    def view(self) -> list[dict]:
        counts = dict(self.conn.execute("SELECT source, COUNT(*) FROM watch_items GROUP BY source").fetchall())
        out = []
        for name, meta in SOURCES.items():
            st = self.state(name)
            out.append({"source": name, "label": meta["label"], "tier": meta["tier"], "every_min": meta["every_min"], "filtered": meta["filter"],
                        "enabled": st.get("enabled", True), "allowed": self.allowed(name), "last_run": st.get("last_run"), "ok": st.get("ok"),
                        "result": st.get("result"), "items": counts.get(name, 0), "running": name in self.running})
        return out

    def unmined(self, limit: int) -> list[tuple[int, str, str, str]]:
        """(id, tier, link, text) for items the miner has not read, newest first; text is the redacted body
        held in memory since the fetch, or the stored excerpt after a restart."""
        rows = self.conn.execute("SELECT id, tier, link, title, excerpt FROM watch_items WHERE mined_at IS NULL "
                                 "ORDER BY CASE tier WHEN 'official' THEN 0 WHEN 'community' THEN 1 ELSE 2 END, published DESC LIMIT ?",
                                 (limit,)).fetchall()
        return [(r[0], r[1], r[2], self.bodies.get(r[0]) or f"{r[3]}\n{r[4]}") for r in rows]

    def mark_mined(self, item_id: int) -> None:
        self.conn.execute("UPDATE watch_items SET mined_at=? WHERE id=?", (time.time(), item_id))
        self.conn.commit()
        self.bodies.pop(item_id, None)

    def prune(self) -> int:
        n = self.conn.execute("DELETE FROM watch_items WHERE published<?", (time.time() - RETENTION_DAYS * 86400,)).rowcount
        self.conn.commit()
        return n


def mount_watch(app, *, conn: sqlite3.Connection, settings, db, require_auth: Callable, tokens) -> WatchStore:
    from fastapi import APIRouter, Depends, Header, HTTPException, Query

    store = WatchStore(conn, db.kv_get, db.kv_set, lambda: httpx.AsyncClient())
    offline = bool(getattr(settings, "offline", False))

    r = APIRouter(prefix="/api/admin/watch", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    @r.get("")
    def view(tier: str | None = None, source: str | None = None, topic: str | None = None, limit: int = Query(default=60, le=200)):
        return {"sources": store.view(), "items": store.items(limit, tier, source, topic), "trending": store.trending(),
                "topics": list(TOPICS), "community": store.community_enabled(), "offline": offline}

    @r.post("/{source}/run")
    async def run(source: str):
        if source not in SOURCES:
            raise HTTPException(404, "No such source")
        return await store.run(source)

    @r.post("/{source}/toggle")
    def toggle(source: str, body: ToggleBody):
        if source not in SOURCES:
            raise HTTPException(404, "No such source")
        store._save_state(source, enabled=body.enabled)
        return {"ok": True}

    app.include_router(r)

    @app.get("/api/watch/latest", tags=["calls"])
    def latest(authorization: str | None = Header(default=None)):
        """For the phone's Protect tab: the newest official warnings (public-domain government sources only)."""
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        if not tokens or not tokens.lookup(tok):
            raise HTTPException(401, "This device is not linked to Security Center")
        return {"items": [{k: i[k] for k in ("title", "label", "link", "published", "excerpt", "topics")}
                          for i in store.items(12, tier="official", days=45)]}

    async def loop():
        await asyncio.sleep(90)
        while True:
            if not offline and os.environ.get("WATCH_DISABLED", "0") != "1":
                for name in SOURCES:
                    if store.due(name):
                        await store.run(name)
                        await asyncio.sleep(5)              # one site at a time, never in a burst
                if time.time() - float(store.state("_prune").get("last_run") or 0) > 86400:
                    store.prune()
                    store._save_state("_prune", last_run=time.time())
            await asyncio.sleep(300)

    @app.on_event("startup")
    async def _start():
        try:
            asyncio.get_running_loop().create_task(loop())
        except RuntimeError:   # pragma: no cover
            pass

    app.state.watch = store
    return store
