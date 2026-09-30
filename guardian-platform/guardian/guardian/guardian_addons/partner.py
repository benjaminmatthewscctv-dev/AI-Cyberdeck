"""Partner feed — what a carrier, credit union or MSP actually consumes.

The pitch is "a feed your existing resolver already knows how to eat, whose failure mode is
'falls back to normal DNS'". That feed is an RPZ zone: BIND, Unbound (via rpz module), PowerDNS,
Knot and Infoblox all pull one over AXFR or HTTPS and apply it locally. Nothing sits inline.

Routes (all need `X-Partner-Key`; keys are minted from the dashboard):
    GET  /api/partner/feed.rpz                 RPZ zone: NXDOMAIN for block, CNAME to the block page for hold
    GET  /api/partner/feed.json?since=<ts>     {domains:[{domain, score, category, action, first_seen, last_seen, cluster}]}
    GET  /api/partner/feed.txt                 one registered domain per line (for firewalls / Pi-hole style lists)
    POST /api/partner/check                    {domains:[...]} up to 500 -> verdicts, never logged
    GET  /api/partner/clusters                 takedown feed: operations with indicators, status
    GET  /api/partner/stats                    published accuracy + volume — the numbers in the pitch
Dashboard (require_auth):
    GET/POST/DELETE /api/partner/keys          mint / list / revoke partner keys (name, tier, rate limit)

What goes in the feed: only verdicts at or above the block threshold from the verdict cache, threat
feeds and clusters — attacker infrastructure. Household overrides never leak into the feed (they are
one family's opinion). Allowed lookups are never in it because they are never stored.

Rate limits are per key per minute; every feed pull and every bulk check is audited by key name and
count, never by content.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from .. import domains
from .clusters import ClusterStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS partner_keys (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'pilot',        -- pilot | production
    key_hash TEXT NOT NULL UNIQUE,
    rate_per_min INTEGER NOT NULL DEFAULT 60,
    created_at REAL NOT NULL,
    last_seen REAL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS partner_pulls (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, key_id INTEGER NOT NULL, route TEXT NOT NULL, n INTEGER NOT NULL
);
"""


class KeyBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    tier: str = Field(default="pilot", pattern=r"^(pilot|production)$")
    rate_per_min: int = Field(default=60, ge=1, le=6000)


class CheckBody(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=500)


class PartnerStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()

    @staticmethod
    def _hash(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()

    def mint(self, name: str, tier: str, rate: int) -> tuple[dict, str]:
        key = "gp_" + secrets.token_urlsafe(24)
        cur = self.conn.execute("INSERT INTO partner_keys(name, tier, key_hash, rate_per_min, created_at) VALUES (?,?,?,?,?)",
                                (name.strip(), tier, self._hash(key), rate, time.time()))
        self.conn.commit()
        return {"id": cur.lastrowid, "name": name.strip(), "tier": tier, "rate_per_min": rate}, key

    def lookup(self, key: str | None) -> dict | None:
        if not key or not key.startswith("gp_"):
            return None
        r = self.conn.execute("SELECT id, name, tier, rate_per_min FROM partner_keys WHERE key_hash=? AND revoked=0",
                              (self._hash(key),)).fetchone()
        if not r:
            return None
        self.conn.execute("UPDATE partner_keys SET last_seen=? WHERE id=?", (time.time(), r[0]))
        self.conn.commit()
        return {"id": r[0], "name": r[1], "tier": r[2], "rate_per_min": r[3]}

    def list(self) -> list[dict]:
        cur = self.conn.execute("SELECT id, name, tier, rate_per_min, created_at, last_seen FROM partner_keys WHERE revoked=0 ORDER BY id")
        cols = [c[0] for c in cur.description]
        out = [dict(zip(cols, r)) for r in cur.fetchall()]
        for k in out:
            k["pulls_7d"] = self.conn.execute("SELECT COUNT(*) FROM partner_pulls WHERE key_id=? AND ts>?",
                                              (k["id"], time.time() - 7 * 86400)).fetchone()[0]
        return out

    def revoke(self, key_id: int) -> None:
        self.conn.execute("UPDATE partner_keys SET revoked=1 WHERE id=?", (key_id,))
        self.conn.commit()

    def pull(self, key_id: int, route: str, n: int) -> None:
        self.conn.execute("INSERT INTO partner_pulls(ts, key_id, route, n) VALUES (?,?,?,?)", (time.time(), key_id, route, n))
        self.conn.commit()

    def volume(self, days: int = 30) -> dict:
        since = time.time() - days * 86400
        rows = self.conn.execute("SELECT route, COUNT(*), SUM(n) FROM partner_pulls WHERE ts>? GROUP BY route", (since,)).fetchall()
        return {r[0]: {"calls": r[1], "items": r[2] or 0} for r in rows}


# ---------------------------------------------------------------- feed assembly
def feed_rows(conn: sqlite3.Connection, feeds, clusters: ClusterStore, block_threshold: int, since: float | None = None) -> list[dict]:
    """Verdict cache (score >= threshold) + threat-feed hosts + clustered domains, de-duplicated to
    the registered domain, highest score wins."""
    out: dict[str, dict] = {}
    now = time.time()
    for host, score, category, reasons, source, expires in conn.execute(
            "SELECT host, score, category, reasons, source, expires_at FROM verdicts WHERE score>=? AND expires_at>?",
            (block_threshold, now)):
        reg = domains.registered_domain(host) or host
        if domains.should_skip(reg):
            continue
        cur = out.get(reg)
        if not cur or score > cur["score"]:
            out[reg] = {"domain": reg, "score": int(score), "category": category or "suspicious",
                        "action": "hold" if category in _escalate() else "block", "source": source,
                        "first_seen": now - 86400, "last_seen": now, "cluster": None}
    for host, src in getattr(feeds, "bad_source", {}).items():
        reg = domains.registered_domain(host) or host
        if reg not in out:
            out[reg] = {"domain": reg, "score": 100, "category": "known_threat", "action": "block", "source": src,
                        "first_seen": now - 86400, "last_seen": now, "cluster": None}
    for c in clusters.list_clusters():
        if c["status"] == "ignored":
            continue
        for i in clusters.cluster(c["id"])["indicators"]:
            if i["kind"] != "domain":
                continue
            row = out.setdefault(i["value"], {"domain": i["value"], "score": 100, "category": "known_threat", "action": "hold",
                                              "source": "cluster", "first_seen": i["first_seen"], "last_seen": i["last_seen"]})
            row["cluster"] = c["id"]
            row["first_seen"] = min(row.get("first_seen", i["first_seen"]), i["first_seen"])
            row["last_seen"] = max(row.get("last_seen", i["last_seen"]), i["last_seen"])
    rows = sorted(out.values(), key=lambda r: (-r["score"], r["domain"]))
    if since:
        rows = [r for r in rows if r["last_seen"] >= since]
    return rows


def _escalate() -> set[str]:
    try:
        from ..pipeline import ESCALATE
        return set(ESCALATE)
    except Exception:
        return set()


def render_rpz(rows: list[dict], zone: str, block_page_host: str | None, serial: int) -> str:
    """RFC-draft RPZ: CNAME . = NXDOMAIN (block); CNAME <host>. = redirect (hold -> friendly page).
    Wildcards cover every subdomain of a registered domain."""
    L = [f"$TTL 300", f"@ SOA {zone}. hostmaster.{zone}. {serial} 3600 900 604800 300", f"@ NS localhost.", ""]
    for r in rows:
        target = f"{block_page_host}." if (r["action"] == "hold" and block_page_host) else "."
        L.append(f"{r['domain']} CNAME {target}")
        L.append(f"*.{r['domain']} CNAME {target}")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- mount
def mount_partner(app: FastAPI, *, conn: sqlite3.Connection, feeds, clusters: ClusterStore, require_auth,
                  block_threshold: int, public_host: str, ingest_store=None, corpus_getter=None) -> PartnerStore:
    store = PartnerStore(conn)
    zone = os.environ.get("RPZ_ZONE", "rpz.guardian.local")
    block_page = os.environ.get("RPZ_BLOCK_PAGE_HOST", public_host or "")
    windows: dict[int, deque] = defaultdict(deque)

    def partner(request: Request, x_partner_key: str | None = Header(default=None)) -> dict:
        k = store.lookup(x_partner_key)
        if not k:
            raise HTTPException(401, "Partner key missing or revoked")
        w, now = windows[k["id"]], time.time()
        while w and w[0] < now - 60:
            w.popleft()
        if len(w) >= k["rate_per_min"]:
            raise HTTPException(429, "Rate limit for this key; try again in a minute")
        w.append(now)
        return k

    pr = APIRouter(prefix="/api/partner", tags=["partner"])

    @pr.get("/feed.rpz", response_class=PlainTextResponse)
    def feed_rpz(k: dict = Depends(partner)):
        rows = feed_rows(conn, feeds, clusters, block_threshold)
        store.pull(k["id"], "feed.rpz", len(rows))
        return render_rpz(rows, zone, block_page or None, int(time.time()))

    @pr.get("/feed.json")
    def feed_json(since: float | None = Query(default=None), k: dict = Depends(partner)):
        rows = feed_rows(conn, feeds, clusters, block_threshold, since)
        store.pull(k["id"], "feed.json", len(rows))
        return {"generated": time.time(), "count": len(rows), "block_threshold": block_threshold, "domains": rows}

    @pr.get("/feed.txt", response_class=PlainTextResponse)
    def feed_txt(k: dict = Depends(partner)):
        rows = feed_rows(conn, feeds, clusters, block_threshold)
        store.pull(k["id"], "feed.txt", len(rows))
        return "\n".join(r["domain"] for r in rows) + "\n"

    @pr.post("/check")
    def bulk_check(body: CheckBody, k: dict = Depends(partner)):
        index = {r["domain"]: r for r in feed_rows(conn, feeds, clusters, block_threshold)}
        out = []
        for d in body.domains[:500]:
            host = domains.normalize(d.strip().split("://")[-1].split("/")[0].split(":")[0])
            reg = domains.registered_domain(host) or host
            hit = index.get(reg)
            out.append({"domain": d, "action": hit["action"] if hit else "allow", "score": hit["score"] if hit else 0,
                        "category": hit["category"] if hit else None, "cluster": hit.get("cluster") if hit else None})
        store.pull(k["id"], "check", len(out))               # count only; the domains are not logged
        return {"results": out}

    @pr.get("/clusters")
    def takedown_feed(status: str | None = None, k: dict = Depends(partner)):
        cl = [c for c in clusters.list_clusters(status) if c["status"] != "ignored"]
        out = []
        for c in cl:
            full = clusters.cluster(c["id"])
            out.append({"id": c["id"], "label": c["label"], "status": c["status"], "updated_at": c["updated_at"],
                        "households": c["hits"], "indicators": [{"kind": i["kind"], "value": i["value"],
                                                                  "first_seen": i["first_seen"], "last_seen": i["last_seen"]}
                                                                 for i in full["indicators"]]})
        store.pull(k["id"], "clusters", len(out))
        return {"clusters": out}

    @pr.get("/stats")
    def stats(k: dict = Depends(partner)):
        corpus = corpus_getter() if corpus_getter else None
        rows = feed_rows(conn, feeds, clusters, block_threshold)
        cl = clusters.list_clusters()
        return {"generated": time.time(),
                "accuracy": ({"run_id": corpus.get("run_id"), "recall": corpus["metrics"].get("recall"),
                              "false_positive_rate": corpus["metrics"].get("fpr"), "sample_counts": corpus.get("sample_counts")}
                             if corpus else None),
                "feed": {"domains": len(rows), "hold": sum(r["action"] == "hold" for r in rows),
                         "block": sum(r["action"] == "block" for r in rows)},
                "operations": {"total": len(cl), "reported": sum(c["status"] == "reported" for c in cl),
                               "takedown": sum(c["status"] == "takedown" for c in cl)},
                "sessions": (ingest_store.overview(30)["sessions"] if ingest_store else None)}

    app.include_router(pr)

    keys = APIRouter(prefix="/api/partner/keys", tags=["partner-admin"], dependencies=[Depends(require_auth)])

    @keys.get("")
    def list_keys():
        return {"keys": store.list(), "volume_30d": store.volume()}

    @keys.post("")
    def mint_key(body: KeyBody):
        meta, key = store.mint(body.name, body.tier, body.rate_per_min)
        clusters.audit("dashboard", "partner_key_mint", body.name)
        return {**meta, "key": key}

    @keys.delete("/{key_id}")
    def revoke_key(key_id: int):
        store.revoke(key_id)
        clusters.audit("dashboard", "partner_key_revoke", str(key_id))
        return {"ok": True}

    app.include_router(keys)
    return store
