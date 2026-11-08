"""Threat intel: pull public spam-call and scam-site databases into the node, on a schedule.

Both nodes (the home PC and the deck hub) run this independently, so either keeps learning while the
other is away. Sources are free, public and allowed to be fetched automatically:

    ftc_dnc         FTC Do Not Call complaints (api.ftc.gov). The API returns only the newest 50
                    complaints per request (paging and filters are ignored), so it is polled and the
                    results accumulate. DEMO_KEY allows ~10 requests/hour; set FTC_API_KEY (free, from
                    api.data.gov) for 1000/hour.
    fcc_unwanted    FCC consumer complaints, issue "Unwanted Calls", with the reported caller ID
                    (opendata.fcc.gov, Socrata; no key needed).
    phishing_db     Phishing.Database ACTIVE phishing domains (github, ~500k lines).
    threatfox       abuse.ch ThreatFox recent IOCs: domains and URL hosts at confidence >= 75.

Numbers are never stored in the clear: each is normalised to E.164 and salted-hashed with CALLER_SALT,
the same hash the phones' lookups use. Domain feeds are written to DATA_DIR/feeds/intel_<source>.txt and
loaded by FeedStore, which drops any entry whose registered domain is a popular site (a feed mistake
must never block a bank). Commercial caller-ID databases and community sites (Hiya, Truecaller,
Nomorobo, 800notes) do not permit automated pulls and are not used.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable

import httpx
from pydantic import BaseModel, Field

from .callers import number_hash


def _abusech_key() -> str:
    from ..feeds import abusech_key
    return abusech_key()


class ToggleBody(BaseModel):
    enabled: bool


class NumberBody(BaseModel):
    number: str = Field(min_length=3, max_length=32)

log = logging.getLogger("guardian.intel")

UA = "GuardianSecurityCenter/1.0 (home scam protection; contact: node administrator)"
RETENTION_DAYS = 120
MAX_DOMAIN_BYTES = 64 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS caller_intel (
    nhash TEXT NOT NULL,
    source TEXT NOT NULL,
    category TEXT NOT NULL,              -- scam | robocall | spam
    reports INTEGER NOT NULL DEFAULT 1,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    detail TEXT NOT NULL DEFAULT '',     -- the complaint subject, e.g. "Computer & technical support"
    PRIMARY KEY (nhash, source)
);
CREATE INDEX IF NOT EXISTS caller_intel_seen ON caller_intel(last_seen);
CREATE TABLE IF NOT EXISTS intel_seen (source TEXT NOT NULL, ref TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY (source, ref));
"""

# FTC complaint subject -> category. Impersonation and fake tech support are scams; the rest are
# unwanted sales calls (a robocall when the complaint says it was prerecorded).
FTC_SCAM_SUBJECTS = ("pretending to be government", "technical support", "lotteries", "prizes", "sweepstakes")


def e164(raw: str) -> str | None:
    """US/Canada numbers only (NANP): +1 NXX NXX XXXX. Anything else (dates, junk) is rejected."""
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 10:
        d = "1" + d
    if len(d) != 11 or not d.startswith("1") or d[1] in "01" or d[4] in "01":
        return None
    return "+" + d


class IntelStore:
    def __init__(self, conn: sqlite3.Connection, salt: str, feeds_dir: Path, kv_get: Callable, kv_set: Callable,
                 http_factory: Callable[[], httpx.AsyncClient]):
        self.conn, self.salt, self.feeds_dir = conn, salt, Path(feeds_dir)
        self.kv_get, self.kv_set, self.http_factory = kv_get, kv_set, http_factory
        conn.executescript(SCHEMA)
        conn.commit()
        self.running: set[str] = set()
        self.on_domains: Callable[[], None] | None = None     # set by mount_intel: reload feeds + forget stale verdicts

    # ------------------------------------------------------------ state per source
    def state(self, source: str) -> dict:
        try:
            return json.loads(self.kv_get(f"intel:{source}") or "{}")
        except ValueError:
            return {}

    def _save_state(self, source: str, **kw) -> None:
        st = self.state(source)
        st.update(kw)
        self.kv_set(f"intel:{source}", json.dumps(st))

    def enabled(self, source: str) -> bool:
        return self.state(source).get("enabled", True)

    # ------------------------------------------------------------ numbers
    def _seen(self, source: str, ref: str) -> bool:
        return self.conn.execute("SELECT 1 FROM intel_seen WHERE source=? AND ref=?", (source, ref)).fetchone() is not None

    def add_number(self, source: str, ref: str, raw_number: str, category: str, detail: str, ts: float) -> bool:
        """One complaint. Returns True when it was new. The number is hashed before it touches the database."""
        n = e164(raw_number)
        if not n or self._seen(source, ref):
            return False
        self.conn.execute("INSERT OR IGNORE INTO intel_seen(source, ref, ts) VALUES (?,?,?)", (source, ref, time.time()))
        nh = number_hash(n, self.salt)
        row = self.conn.execute("SELECT category FROM caller_intel WHERE nhash=? AND source=?", (nh, source)).fetchone()
        if row:
            # a number reported as a scam stays a scam even if a later complaint says "other"
            cat = "scam" if "scam" in (row[0], category) else ("robocall" if "robocall" in (row[0], category) else category)
            self.conn.execute("UPDATE caller_intel SET reports=reports+1, last_seen=MAX(last_seen, ?), category=?, "
                              "detail=CASE WHEN ?='scam' THEN ? ELSE detail END WHERE nhash=? AND source=?",
                              (ts, cat, category, detail[:120], nh, source))
        else:
            self.conn.execute("INSERT INTO caller_intel(nhash, source, category, reports, first_seen, last_seen, detail) "
                              "VALUES (?,?,?,1,?,?,?)", (nh, source, category, ts, ts, detail[:120]))
        return True

    def lookup_hash(self, nh: str) -> dict | None:
        rows = self.conn.execute("SELECT source, category, reports, last_seen, detail FROM caller_intel WHERE nhash=?", (nh,)).fetchall()
        if not rows:
            return None
        reports = sum(r[2] for r in rows)
        cats = {r[1] for r in rows}
        cat = "scam" if "scam" in cats else ("robocall" if "robocall" in cats else "spam")
        # one government complaint is a hint, not a verdict: the phone only rejects scam at 70+
        confidence = min(95, 40 + 15 * reports + (10 if cat == "scam" else 0))
        detail = next((r[4] for r in rows if r[1] == cat and r[4]), "")
        srcs = sorted({"FTC" if r[0] == "ftc_dnc" else "FCC" if r[0] == "fcc_unwanted" else r[0] for r in rows})
        return {"category": cat, "confidence": confidence, "reports": reports,
                "reason": f"{reports} complaint{'s' if reports != 1 else ''} to the {' and '.join(srcs)}" + (f": {detail}" if detail else ""),
                "sources": srcs}

    def counts(self) -> dict:
        r = self.conn.execute(
            "SELECT COUNT(*), SUM(c='scam'), SUM(c='robocall'), SUM(c='spam') FROM (SELECT nhash, "
            "CASE WHEN SUM(category='scam') THEN 'scam' WHEN SUM(category='robocall') THEN 'robocall' ELSE 'spam' END c "
            "FROM caller_intel GROUP BY nhash)").fetchone()
        domains = {}
        for p in self.feeds_dir.glob("intel_*.txt"):
            try:
                domains[p.stem[6:]] = sum(1 for l in p.read_text(errors="replace").splitlines() if l and not l.startswith("#"))
            except OSError:
                pass
        return {"numbers": r[0] or 0, "scam": r[1] or 0, "robocall": r[2] or 0, "spam": r[3] or 0, "domains": domains}

    def prune(self) -> int:
        cutoff = time.time() - RETENTION_DAYS * 86400
        n = self.conn.execute("DELETE FROM caller_intel WHERE last_seen<?", (cutoff,)).rowcount
        self.conn.execute("DELETE FROM intel_seen WHERE ts<?", (cutoff,))
        self.conn.commit()
        return n

    # ------------------------------------------------------------ sources
    async def ftc_dnc(self, http: httpx.AsyncClient) -> dict:
        key = os.environ.get("FTC_API_KEY") or "DEMO_KEY"
        r = await http.get("https://api.ftc.gov/v0/dnc-complaints", params={"api_key": key, "items_per_page": 50},
                           headers={"User-Agent": UA}, timeout=60)
        if r.status_code == 429:
            return {"added": 0, "note": "FTC rate limit reached (DEMO_KEY allows ~10 requests/hour); set FTC_API_KEY"}
        r.raise_for_status()
        added = 0
        for item in r.json().get("data", []):
            a = item.get("attributes") or {}
            subject = str(a.get("subject") or "")
            try:
                ts = time.mktime(time.strptime(str(a.get("created-date")), "%Y-%m-%d %H:%M:%S"))
            except (TypeError, ValueError):
                continue                                              # malformed rows exist in this feed
            low = subject.lower()
            cat = "scam" if any(s in low for s in FTC_SCAM_SUBJECTS) else (
                "robocall" if str(a.get("recorded-message-or-robocall")) == "Y" else "spam")
            added += self.add_number("ftc_dnc", str(item.get("id") or a.get("seq")), str(a.get("company-phone-number") or ""),
                                     cat, " ".join(subject.split()), ts)
        self.conn.commit()
        return {"added": added, "remaining": r.headers.get("x-ratelimit-remaining")}

    async def fcc_unwanted(self, http: httpx.AsyncClient) -> dict:
        since = self.state("fcc_unwanted").get("cursor") or time.strftime("%Y-%m-%dT00:00:00", time.gmtime(time.time() - 30 * 86400))
        added, newest, offset = 0, since, 0
        while offset < 50000:
            r = await http.get("https://opendata.fcc.gov/resource/3xyp-aqkj.json", headers={"User-Agent": UA}, timeout=90, params={
                "$select": "id,ticket_created,caller_id_number,advertiser_business_phone_number,type_of_call_or_messge",
                "$where": f"issue='Unwanted Calls' AND ticket_created > '{since}' AND caller_id_number != ''",
                "$order": "ticket_created ASC", "$limit": 5000, "$offset": offset})
            r.raise_for_status()
            rows = r.json()
            for row in rows:
                ts_s = str(row.get("ticket_created", ""))[:19]
                try:
                    ts = time.mktime(time.strptime(ts_s, "%Y-%m-%dT%H:%M:%S"))
                except ValueError:
                    continue
                kind = str(row.get("type_of_call_or_messge") or "")
                cat = "robocall" if re.search(r"(?i)prerecord|robo|artificial", kind) else "spam"
                for field in ("caller_id_number", "advertiser_business_phone_number"):
                    if row.get(field):
                        added += self.add_number("fcc_unwanted", f"{row.get('id')}:{field}", row[field], cat, kind, ts)
                newest = max(newest, ts_s)
            self.conn.commit()
            if len(rows) < 5000:
                break
            offset += 5000
        self._save_state("fcc_unwanted", cursor=newest)
        return {"added": added}

    async def _domain_feed(self, http: httpx.AsyncClient, name: str, url: str, parse: Callable[[bytes], set[str]]) -> dict:
        async with http.stream("GET", url, headers={"User-Agent": UA}, timeout=180, follow_redirects=True) as r:
            r.raise_for_status()
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > MAX_DOMAIN_BYTES:
                    raise ValueError(f"{name}: feed larger than {MAX_DOMAIN_BYTES // 1048576} MB, refused")
        return self._store_domains(name, url, parse(bytes(buf)))

    def _store_domains(self, name: str, url: str, hosts: set[str]) -> dict:
        if len(hosts) < 10:
            raise ValueError(f"{name}: only {len(hosts)} entries parsed; keeping the previous list")
        self.feeds_dir.mkdir(parents=True, exist_ok=True)
        path = self.feeds_dir / f"intel_{name}.txt"
        before = set(path.read_text(errors="replace").splitlines()) if path.exists() else set()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(f"# {name} ({url}) fetched {time.strftime('%Y-%m-%d %H:%M')}\n" + "\n".join(sorted(hosts)) + "\n")
        tmp.replace(path)
        return {"added": len(hosts - before), "total": len(hosts)}

    @staticmethod
    def _parse_lines(data: bytes) -> set[str]:
        out = set()
        for line in data.decode("utf-8", "replace").splitlines():
            h = line.strip().lower().rstrip(".")
            if h and not h.startswith("#") and "." in h and " " not in h and len(h) <= 253:
                out.add(h)
        return out

    @staticmethod
    def _parse_threatfox(data: bytes) -> set[str]:
        """ThreatFox IOCs at confidence 75+ -> hosts. Reads the API reply ({query_status, data: [...]}, field "ioc")
        and the older export shape ({id: [ {ioc_value...} ]})."""
        from urllib.parse import urlsplit
        out = set()
        doc = json.loads(data.decode("utf-8", "replace"))
        groups = [doc.get("data")] if isinstance(doc.get("data"), list) else list(doc.values())
        for iocs in groups:
            for i in iocs if isinstance(iocs, list) else []:
                if not isinstance(i, dict) or int(i.get("confidence_level") or 0) < 75:
                    continue
                v, t = str(i.get("ioc_value") or i.get("ioc") or ""), i.get("ioc_type")
                host = v if t == "domain" else (urlsplit(v).hostname or "" if t == "url" else "")
                if host and "." in host and not re.match(r"^[\d.]+$", host):
                    out.add(host.lower())
        return out

    async def phishing_db(self, http: httpx.AsyncClient) -> dict:
        return await self._domain_feed(http, "phishing_db",
                                       "https://raw.githubusercontent.com/Phishing-Database/Phishing.Database/master/phishing-domains-ACTIVE.txt",
                                       self._parse_lines)

    async def threatfox(self, http: httpx.AsyncClient) -> dict:
        """ThreatFox API (get_iocs, last day) with the abuse.ch Auth-Key header; the old open export is gone (410)."""
        from ..feeds import abusech_key
        key = abusech_key()
        if not key:
            raise ValueError("ThreatFox needs the free abuse.ch key (Quick setup: abuse.ch key)")
        r = await http.post("https://threatfox-api.abuse.ch/api/v1/", json={"query": "get_iocs", "days": 1},
                            headers={"User-Agent": UA, "Auth-Key": key}, timeout=120)
        if r.status_code != 200:
            raise ValueError(f"threatfox: HTTP {r.status_code}")
        if len(r.content) > MAX_DOMAIN_BYTES:
            raise ValueError(f"threatfox: reply larger than {MAX_DOMAIN_BYTES // 1048576} MB, refused")
        return self._store_domains("threatfox", "https://threatfox-api.abuse.ch/api/v1/ get_iocs",
                                   self._parse_threatfox(r.content))

    SOURCES = {
        "ftc_dnc": {"label": "FTC Do Not Call complaints", "kind": "numbers", "every_min": 15},
        "fcc_unwanted": {"label": "FCC unwanted-call complaints", "kind": "numbers", "every_min": 360},
        "phishing_db": {"label": "Phishing.Database active domains", "kind": "domains", "every_min": 720},
        "threatfox": {"label": "abuse.ch ThreatFox (recent, confidence 75+)", "kind": "domains", "every_min": 360},
    }

    async def run(self, source: str, on_domains: Callable[[], None] | None = None) -> dict:
        if source not in self.SOURCES:
            raise KeyError(source)
        if source in self.running:
            return {"ok": False, "note": "already running"}
        self.running.add(source)
        t0 = time.time()
        try:
            async with self.http_factory() as http:
                res = await getattr(self, source)(http)
            ok = True
            reload = on_domains or self.on_domains
            if self.SOURCES[source]["kind"] == "domains" and reload:
                reload()
        except (httpx.HTTPError, ValueError, KeyError, sqlite3.Error) as exc:
            res, ok = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}, False
            log.warning("intel %s failed: %s", source, res["error"])
        finally:
            self.running.discard(source)
        self._save_state(source, last_run=time.time(), ok=ok, result=res, seconds=round(time.time() - t0, 1))
        return {"ok": ok, **res}

    def due(self, source: str) -> bool:
        st = self.state(source)
        every = self.SOURCES[source]["every_min"]
        if source == "ftc_dnc" and not os.environ.get("FTC_API_KEY"):
            every = max(every, 10)                       # DEMO_KEY: ~10/hour across everything using it
        if source == "threatfox":
            from ..feeds import abusech_key
            if not abusech_key():
                return False                             # no key: skip quietly instead of failing every 6 hours
        return st.get("enabled", True) and time.time() - float(st.get("last_run") or 0) >= every * 60

    def view(self) -> list[dict]:
        out = []
        for name, meta in self.SOURCES.items():
            st = self.state(name)
            out.append({"source": name, **meta, "enabled": st.get("enabled", True), "last_run": st.get("last_run"),
                        "ok": st.get("ok"), "result": st.get("result"), "running": name in self.running,
                        "keyed": (bool(os.environ.get("FTC_API_KEY")) if name == "ftc_dnc" else
                                  bool(_abusech_key()) if name == "threatfox" else None)})
        return out


def mount_intel(app, *, conn: sqlite3.Connection, settings, feeds, detector, callers, db, require_auth: Callable) -> IntelStore:
    from fastapi import APIRouter, Depends, HTTPException

    store = IntelStore(conn, callers.salt if callers else "", Path(settings.data_dir) / "feeds", db.kv_get, db.kv_set,
                       lambda: httpx.AsyncClient())
    offline = bool(getattr(settings, "offline", False))
    if callers is not None:
        callers.intel = store                          # CallerStore.lookup falls back to government complaint data

    def domains_changed():
        feeds.load_local()
        detector.feeds_changed()
    store.on_domains = domains_changed

    r = APIRouter(prefix="/api/admin/intel", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    @r.get("")
    def view():
        return {"sources": store.view(), "counts": store.counts(), "offline": offline}

    @r.post("/{source}/run")
    async def run(source: str):
        if source not in store.SOURCES:
            raise HTTPException(404, "No such source")
        return await store.run(source, domains_changed)

    @r.post("/{source}/toggle")
    def toggle(source: str, body: ToggleBody):
        if source not in store.SOURCES:
            raise HTTPException(404, "No such source")
        store._save_state(source, enabled=body.enabled)
        return {"ok": True}

    @r.post("/lookup")
    def lookup(body: NumberBody):
        n = e164(body.number)
        if not n or callers is None:
            raise HTTPException(400, "Enter a US or Canadian number")
        return {"number": n, "intel": store.lookup_hash(number_hash(n, store.salt)), "combined": callers.lookup(n)}

    app.include_router(r)

    async def loop():
        await asyncio.sleep(60)
        while True:
            if not offline and os.environ.get("INTEL_DISABLED", "0") != "1":
                for name in store.SOURCES:
                    if store.due(name):
                        await store.run(name, domains_changed)
                if time.time() - float(store.state("_prune").get("last_run") or 0) > 86400:
                    store.prune()
                    store._save_state("_prune", last_run=time.time())
            await asyncio.sleep(120)

    @app.on_event("startup")
    async def _start():
        try:
            asyncio.get_running_loop().create_task(loop())
        except RuntimeError:   # pragma: no cover
            pass

    app.state.intel = store
    return store
