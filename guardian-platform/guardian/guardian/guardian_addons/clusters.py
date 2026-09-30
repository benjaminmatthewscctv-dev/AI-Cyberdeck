"""Takedown clustering — the backbone.

Cluster *operations*, never people. An observation is "these indicators were seen together in one
scam session or one page scan": a domain, the IP it resolved to, a callback number, a crypto
address, a page-template hash, the remote tool used, a certificate fingerprint. Indicators that
co-occur are linked; connected components are clusters; a cluster is "the same operation we saw
last week".

Two payoffs:
  * predict(indicators) — a brand-new domain that shares an indicator with a known cluster is blocked
    before anyone visits it.
  * report(cluster_id, fmt) — a submission-ready package for IC3, APWG, or a registrar abuse desk,
    with signatures attached, which is what those pipelines are starved of.

Victim-side filter: phone numbers and emails are only *attacker-side* once the same value has been
reported by two or more distinct households. A victim's own number never recurs across households,
so it never becomes cluster-worthy and is purged on the next retention pass.

Storage is the core's SQLite connection; allowed lookups are still never logged — only threats.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import defaultdict

INDICATOR_KINDS = ("domain", "ip", "phone", "email", "crypto", "template", "tool", "cert", "path")
ALWAYS_ATTACKER = {"domain", "ip", "crypto", "template", "tool", "cert", "path"}
# Attributes, not identities: "anydesk" or "/login" describe an operation but do not identify one.
# They are recorded and counted, but never link two sessions into the same cluster and never
# predict a cluster on their own (otherwise every AnyDesk session on earth is one operation).
NON_LINKING = {"tool", "path"}
LINKING = ALWAYS_ATTACKER - NON_LINKING
MIN_SOURCES_FOR_PII_KINDS = 2
_VALID = {
    "domain": re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z0-9\-]{2,63}$"),
    "ip": re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$|^(?=.*:)[0-9a-f:]{3,45}$"),
    "phone": re.compile(r"^\+?\d{7,15}$"),
    "email": re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$"),
    "crypto": re.compile(r"^(?:bc1[a-z0-9]{25,62}|[13][a-km-zA-HJ-NP-Z1-9]{25,34}|0x[a-fA-F0-9]{40})$"),
    "template": re.compile(r"^[a-f0-9]{16,64}$"),
    "tool": re.compile(r"^[a-z0-9_\-.]{2,40}$"),
    "cert": re.compile(r"^[a-f0-9]{16,64}$"),
    "path": re.compile(r"^/[\w\-./%]{0,120}$"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS indicators (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    hits INTEGER NOT NULL DEFAULT 1,
    sources TEXT NOT NULL,              -- json list of distinct source ids (hashed households / scans)
    cluster_id INTEGER,
    UNIQUE(kind, value)
);
CREATE INDEX IF NOT EXISTS indicators_cluster ON indicators(cluster_id);
CREATE TABLE IF NOT EXISTS cooccur (
    a INTEGER NOT NULL, b INTEGER NOT NULL, n INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS clusters (
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',   -- open | reported | takedown | ignored
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL
);
"""


def normalize(kind: str, value: str) -> str | None:
    v = (value or "").strip()
    if kind in ("domain", "email", "tool", "template", "cert"):
        v = v.lower()
    if kind == "phone":
        v = re.sub(r"[^\d+]", "", v)
        if v.startswith("+"):
            v = "+" + re.sub(r"\D", "", v)
        if len(v) == 10 and not v.startswith("+"):
            v = "+1" + v
        elif len(v) == 11 and v.startswith("1"):
            v = "+" + v
    if kind == "domain":
        v = v.rstrip(".")
    if kind == "ip":
        v = v.lower()
        try:
            import ipaddress
            ipaddress.ip_address(v)
        except ValueError:
            return None
    pat = _VALID.get(kind)
    return v if pat and pat.match(v) else None


def template_hash(html: str) -> str:
    """Structure-only hash of a page: tag sequence with text stripped, so restyled copies still match."""
    tags = re.findall(r"<\s*([a-zA-Z][a-zA-Z0-9]*)", html or "")
    return hashlib.sha256(" ".join(t.lower() for t in tags).encode()).hexdigest()[:32]


class ClusterStore:
    def __init__(self, conn):
        self.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()

    # ---------------------------------------------------------------- write
    def audit(self, actor: str, action: str, target: str) -> None:
        self.conn.execute("INSERT INTO audit(ts, actor, action, target) VALUES (?,?,?,?)",
                          (time.time(), actor[:80], action[:40], target[:200]))
        self.conn.commit()

    def add_observation(self, source_id: str, indicators: list[dict], ts: float | None = None) -> list[int]:
        """Record that these indicators were seen together by one source. Returns indicator ids."""
        ts = ts or time.time()
        src = hashlib.sha256(source_id.encode()).hexdigest()[:16]
        ids: list[int] = []
        for ind in indicators:
            kind = ind.get("kind", "")
            value = normalize(kind, ind.get("value", ""))
            if kind not in INDICATOR_KINDS or not value:
                continue
            row = self.conn.execute("SELECT id, sources FROM indicators WHERE kind=? AND value=?", (kind, value)).fetchone()
            if row:
                sources = set(json.loads(row[1]))
                sources.add(src)
                self.conn.execute("UPDATE indicators SET last_seen=?, hits=hits+1, sources=? WHERE id=?",
                                  (ts, json.dumps(sorted(sources)), row[0]))
                ids.append(row[0])
            else:
                cur = self.conn.execute(
                    "INSERT INTO indicators(kind, value, first_seen, last_seen, hits, sources) VALUES (?,?,?,?,1,?)",
                    (kind, value, ts, ts, json.dumps([src])))
                ids.append(cur.lastrowid)
        ids = sorted(set(ids))
        linkable = [i for i in ids if self.conn.execute("SELECT kind FROM indicators WHERE id=?", (i,)).fetchone()[0] not in NON_LINKING]
        for i, a in enumerate(linkable):
            for b in linkable[i + 1:]:
                self.conn.execute("INSERT INTO cooccur(a, b, n) VALUES (?,?,1) ON CONFLICT(a,b) DO UPDATE SET n=n+1", (a, b))
        self.conn.commit()
        return ids

    # ---------------------------------------------------------------- clustering
    def _worthy(self, row) -> bool:
        kind, sources = row["kind"], json.loads(row["sources"])
        return kind in ALWAYS_ATTACKER or len(sources) >= MIN_SOURCES_FOR_PII_KINDS

    def rebuild(self) -> int:
        """Connected components over co-occurrence, restricted to attacker-side indicators.
        Existing cluster ids are kept where a component still contains them (stable labels)."""
        rows = {r["id"]: r for r in self._rows("SELECT * FROM indicators")}
        worthy = {i for i, r in rows.items() if self._worthy(r)}
        parent = {i: i for i in worthy}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for a, b in self.conn.execute("SELECT a, b FROM cooccur").fetchall():
            if a in worthy and b in worthy:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra
        comps: dict[int, list[int]] = defaultdict(list)
        for i in worthy:
            comps[find(i)].append(i)
        now = time.time()
        assigned = 0
        for members in comps.values():
            if len(members) < 2:
                for m in members:
                    self.conn.execute("UPDATE indicators SET cluster_id=NULL WHERE id=?", (m,))
                continue
            existing = [rows[m]["cluster_id"] for m in members if rows[m]["cluster_id"]]
            label = self._label(members, rows)
            if existing:
                cid = max(set(existing), key=existing.count)
                self.conn.execute("UPDATE clusters SET updated_at=?, label=? WHERE id=?", (now, label, cid))
            else:
                cid = self.conn.execute("INSERT INTO clusters(created_at, updated_at, label) VALUES (?,?,?)",
                                        (now, now, label)).lastrowid
            for m in members:
                self.conn.execute("UPDATE indicators SET cluster_id=? WHERE id=?", (cid, m))
            assigned += 1
        for i in rows:
            if i not in worthy:
                self.conn.execute("UPDATE indicators SET cluster_id=NULL WHERE id=?", (i,))
        # a merge leaves the losing cluster row empty: drop it so counts and reports stay honest
        self.conn.execute("DELETE FROM clusters WHERE id NOT IN (SELECT DISTINCT cluster_id FROM indicators WHERE cluster_id IS NOT NULL)")
        self.conn.commit()
        return assigned

    @staticmethod
    def _label(members: list[int], rows: dict) -> str:
        kinds = defaultdict(list)
        for m in members:
            kinds[rows[m]["kind"]].append(rows[m]["value"])
        tools = ", ".join(sorted(kinds.get("tool", []))[:2])
        dom = sorted(kinds.get("domain", []), key=len)[:1]
        bits = []
        if dom:
            bits.append(dom[0])
        if tools:
            bits.append(tools)
        if kinds.get("crypto"):
            bits.append("crypto payout")
        if kinds.get("phone"):
            bits.append(f"{len(kinds['phone'])} callback number{'s' if len(kinds['phone']) != 1 else ''}")
        return " · ".join(bits) or f"operation ({len(members)} indicators)"

    # ---------------------------------------------------------------- read
    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        cur = self.conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def list_clusters(self, status: str | None = None) -> list[dict]:
        sql = "SELECT * FROM clusters" + (" WHERE status=?" if status else "") + " ORDER BY updated_at DESC"
        out = []
        for c in self._rows(sql, (status,) if status else ()):
            inds = self._rows("SELECT kind, COUNT(*) n, SUM(hits) hits, MAX(last_seen) last FROM indicators "
                              "WHERE cluster_id=? GROUP BY kind", (c["id"],))
            c["indicator_count"] = sum(i["n"] for i in inds)
            c["hits"] = sum(i["hits"] or 0 for i in inds)
            c["kinds"] = {i["kind"]: i["n"] for i in inds}
            c["last_seen"] = max((i["last"] or 0) for i in inds) if inds else c["updated_at"]
            out.append(c)
        return out

    def cluster(self, cluster_id: int) -> dict | None:
        c = self._rows("SELECT * FROM clusters WHERE id=?", (cluster_id,))
        if not c:
            return None
        c = c[0]
        c["indicators"] = self._rows("SELECT id, kind, value, first_seen, last_seen, hits, sources FROM indicators "
                                     "WHERE cluster_id=? ORDER BY kind, first_seen", (cluster_id,))
        for i in c["indicators"]:
            i["households"] = len(json.loads(i.pop("sources")))
        return c

    def set_status(self, cluster_id: int, status: str, notes: str | None = None) -> None:
        assert status in ("open", "reported", "takedown", "ignored")
        if notes is None:
            self.conn.execute("UPDATE clusters SET status=?, updated_at=? WHERE id=?", (status, time.time(), cluster_id))
        else:
            self.conn.execute("UPDATE clusters SET status=?, notes=?, updated_at=? WHERE id=?",
                              (status, notes[:2000], time.time(), cluster_id))
        self.conn.commit()

    def predict(self, indicators: list[dict]) -> dict | None:
        """If any attacker-side indicator here already belongs to a cluster, return that cluster's id/label."""
        for ind in indicators:
            kind = ind.get("kind", "")
            if kind not in LINKING:
                continue
            value = normalize(kind, ind.get("value", ""))
            if not value:
                continue
            row = self.conn.execute(
                "SELECT c.id, c.label, c.status FROM indicators i JOIN clusters c ON c.id=i.cluster_id "
                "WHERE i.kind=? AND i.value=? AND c.status!='ignored'", (kind, value)).fetchone()
            if row:
                return {"cluster_id": row[0], "label": row[1], "status": row[2], "matched": f"{kind}:{value}"}
        return None

    def domain_in_cluster(self, registered: str) -> dict | None:
        return self.predict([{"kind": "domain", "value": registered}])

    def purge_orphans(self, older_than_days: int = 30) -> int:
        """Drop phone/email indicators that never recurred across households — a victim's own details."""
        cutoff = time.time() - older_than_days * 86400
        rows = self._rows("SELECT id, sources FROM indicators WHERE kind IN ('phone','email') AND last_seen<?", (cutoff,))
        doomed = [r["id"] for r in rows if len(json.loads(r["sources"])) < MIN_SOURCES_FOR_PII_KINDS]
        for i in doomed:
            self.conn.execute("DELETE FROM indicators WHERE id=?", (i,))
            self.conn.execute("DELETE FROM cooccur WHERE a=? OR b=?", (i, i))
        self.conn.commit()
        return len(doomed)

    # ---------------------------------------------------------------- reports
    def report(self, cluster_id: int, fmt: str = "ic3", reporter: dict | None = None) -> dict | str | None:
        c = self.cluster(cluster_id)
        if not c or not c["indicators"]:
            return None
        by_kind = defaultdict(list)
        for i in c["indicators"]:
            by_kind[i["kind"]].append(i)
        first = min(i["first_seen"] for i in c["indicators"])
        last = max(i["last_seen"] for i in c["indicators"])
        households = len({s for i in self._rows("SELECT sources FROM indicators WHERE cluster_id=?", (cluster_id,))
                          for s in json.loads(i["sources"])})
        reporter = reporter or {}
        base = {
            "cluster_id": cluster_id, "label": c["label"], "first_seen": _iso(first), "last_seen": _iso(last),
            "affected_households": households, "indicator_count": len(c["indicators"]),
            "reporter": reporter, "generated": _iso(time.time()),
        }
        if fmt == "ic3":
            # Shape follows what the IC3 complaint form asks for (free text + indicator list). Submit at ic3.gov.
            out = dict(base)
            out["complaint_type"] = "Tech Support / Government Impersonation / Phishing (operation cluster)"
            out["description"] = (f"Coordinated scam operation observed across {households} household(s) between "
                                  f"{base['first_seen']} and {base['last_seen']}. Indicators below were seen together "
                                  f"in victim-side sessions. No victim identifiers are included.")
            out["websites"] = [i["value"] for i in by_kind["domain"]]
            out["ip_addresses"] = [i["value"] for i in by_kind["ip"]]
            out["phone_numbers"] = [i["value"] for i in by_kind["phone"]]
            out["email_addresses"] = [i["value"] for i in by_kind["email"]]
            out["cryptocurrency_addresses"] = [i["value"] for i in by_kind["crypto"]]
            out["tools_used"] = [i["value"] for i in by_kind["tool"]]
            self.audit(reporter.get("name", "dashboard"), "export_ic3", str(cluster_id))
            return out
        if fmt == "apwg":
            # eCX-style records: one per URL/phone with confidence and first/last seen.
            recs = []
            for kind in ("domain", "phone", "email", "crypto", "ip"):
                for i in by_kind[kind]:
                    recs.append({"type": kind, "value": i["value"], "confidence": min(100, 60 + 10 * i["hits"]),
                                 "first_seen": _iso(i["first_seen"]), "last_seen": _iso(i["last_seen"]),
                                 "brand": None, "cluster": cluster_id})
            self.audit(reporter.get("name", "dashboard"), "export_apwg", str(cluster_id))
            return {"records": recs, **base}
        if fmt == "abuse":
            lines = [f"Subject: Abuse report — phishing / scam infrastructure (cluster {cluster_id})", "",
                     "Hello,", "",
                     f"We are reporting active scam infrastructure observed between {base['first_seen']} and "
                     f"{base['last_seen']} affecting {households} household(s) using our protection service.", "",
                     "Domains:"] + [f"  - {i['value']}" for i in by_kind["domain"]]
            if by_kind["ip"]:
                lines += ["", "Hosting IPs:"] + [f"  - {i['value']}" for i in by_kind["ip"]]
            if by_kind["phone"]:
                lines += ["", "Callback numbers used by the operation:"] + [f"  - {i['value']}" for i in by_kind["phone"]]
            if by_kind["crypto"]:
                lines += ["", "Payout wallets:"] + [f"  - {i['value']}" for i in by_kind["crypto"]]
            if by_kind["tool"]:
                lines += ["", "Remote-control tooling: " + ", ".join(i["value"] for i in by_kind["tool"])]
            lines += ["", "These indicators were observed together in victim-side sessions; we hold no victim data "
                      "in this report. Please suspend the listed resources. We can provide timestamps on request.", "",
                      f"— {reporter.get('name', 'Guardian Security Center')} {reporter.get('email', '')}".strip()]
            self.audit(reporter.get("name", "dashboard"), "export_abuse", str(cluster_id))
            return "\n".join(lines)
        return None


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
