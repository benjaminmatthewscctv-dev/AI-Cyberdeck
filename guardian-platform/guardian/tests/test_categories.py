"""Household block lists: parsing, matching, the resolver, the site check, counts, admin routes, replication."""
import asyncio
import os

import httpx
import pytest
from dnslib import DNSRecord

from guardian.guardian_addons.categories import CATEGORIES, TV_SCAMS_RE, CategoryStore, parse_list

ADS = "\n".join(["# Steven Black hosts", "127.0.0.1 localhost", "0.0.0.0 0.0.0.0", "0.0.0.0 doubleclick.net", "0.0.0.0 ads.tracker-example.net  # comment",
                 "0.0.0.0 blogspot.com", "0.0.0.0 raw.githubusercontent.com", "0.0.0.0 bad_host!.com"] +
                [f"0.0.0.0 ad{i}.example-ads.net" for i in range(1200)])
ADULT = "\n".join([f"0.0.0.0 adult{i}.example" for i in range(1100)] + ["0.0.0.0 1001truyen.blogspot.com"])


def test_parse_list():
    wild, exact = parse_list(ADS)
    assert "doubleclick.net" in wild and "ads.tracker-example.net" in wild
    assert "blogspot.com" in exact and "blogspot.com" not in wild           # a shared platform never matches its subdomains
    assert "raw.githubusercontent.com" not in wild | exact                  # the node needs it
    assert not {"localhost", "0.0.0.0"} & (wild | exact) and len(wild) == 1202


def _store(tmp_path, mock=None):
    import sqlite3
    s = CategoryStore(sqlite3.connect(":memory:"), tmp_path,
                      http_factory=(lambda: httpx.AsyncClient(transport=httpx.MockTransport(mock))) if mock else None)
    return s


def test_match_and_refresh(tmp_path):
    def handler(req):
        return httpx.Response(200, text=ADS if "porn" not in str(req.url) else ADULT)
    s = _store(tmp_path, handler)
    assert asyncio.run(s.refresh("ads")) == {"ok": True, "entries": 1203} and asyncio.run(s.refresh("adult"))["ok"]
    assert s.match("stats.g.doubleclick.net") is None                       # lists are off until switched on
    s.set_enabled("ads", True)
    assert s.match("stats.g.doubleclick.net") == "ads" and s.match("doubleclick.net.") == "ads"
    assert s.match("blogspot.com") == "ads" and s.match("myblog.blogspot.com") is None
    assert s.match("adult3.example") is None
    s.set_enabled("adult", True)
    assert s.match("www.adult3.example") == "adult" and s.match("1001truyen.blogspot.com") == "adult"
    assert s.match("example.org") is None
    # a short or failed download never replaces a good list
    s.http_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="0.0.0.0 a.com")))
    r = asyncio.run(s.refresh("ads"))
    assert not r["ok"] and "keeping the previous list" in r["error"] and s.match("doubleclick.net") == "ads"
    s.http_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert asyncio.run(s.refresh("ads"))["error"] == "HTTP 503"
    s2 = _store(tmp_path)                                                    # lists load from disk on start
    s2.set_enabled("ads", True)
    assert s2.match("doubleclick.net") == "ads" and s2.info["ads"]["entries"] == 1203


def test_counts_only(tmp_path):
    s = _store(tmp_path)
    for _ in range(3):
        s.count("ads")
    s.count("adult")
    assert s.totals() == {"ads": 3, "adult": 1, "gaming_scams": 0, "tv_scams": 0}
    s.count("ads")
    assert s.totals()["ads"] == 4
    dump = "\n".join(s.conn.iterdump())
    assert "doubleclick" not in dump                                         # never which site


@pytest.fixture
def app(tmp_path):
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    st = c.app.state.categories
    st.http_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=ADULT if "porn" in str(r.url) else ADS)))
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    return c, db, {"Authorization": f"Bearer {tok}"}


def test_admin_routes_site_check_and_dashboard(app):
    c, db, h = app
    v = c.get("/api/admin/categories").json()["categories"]
    assert [x["key"] for x in v] == ["ads", "adult", "gaming_scams", "tv_scams"]
    assert not any(x["enabled"] for x in v if x["key"] != "tv_scams")      # tv_scams is on by default
    assert next(x for x in v if x["key"] == "tv_scams")["enabled"]
    v = c.post("/api/admin/categories/ads", json={"enabled": True}).json()["categories"]
    assert v[0]["enabled"] and v[0]["entries"] == 0                          # the test node is offline: no download on switch-on
    assert c.post("/api/admin/categories/ads/refresh").json() == {"ok": True, "entries": 1203}
    assert c.post("/api/admin/categories/nope", json={"enabled": True}).status_code == 404
    t = c.get("/api/admin/categories/test?domain=https://stats.doubleclick.net/x").json()
    assert t == {"domain": "stats.doubleclick.net", "listed_in": ["ads"], "blocked_by": "ads"}
    r = c.post("/api/ext/check", headers=h, json={"url": "https://doubleclick.net/pixel"}).json()
    assert r["action"] == "block" and r["category"] == "list_ads" and "ad and tracker" in r["reasons"][0]
    c.post("/api/overrides", json={"domain": "doubleclick.net", "action": "allow"})
    assert c.post("/api/ext/check", headers=h, json={"url": "https://doubleclick.net/pixel"}).json()["category"] != "list_ads"
    c.app.state.categories.count("ads")
    assert c.get("/api/circle/dashboard", headers=h).json()["totals"]["ads_blocked"] == 1
    c.post("/api/logout")
    assert c.get("/api/admin/categories").status_code == 401


def test_resolver_blocks_listed_hosts_even_in_shadow_mode(app):
    c, db, h = app
    from guardian.config import Settings, parse_nets
    from guardian.dns_server import DNSHandler
    st = c.app.state.categories
    asyncio.run(st.refresh("ads"))
    st.set_enabled("ads", True)
    s = Settings(offline=True)
    s.allowed_client_nets = parse_nets("192.168.0.0/16")

    class Det:
        stopped_count = 0
        async def decide(self, q, d):
            from guardian.pipeline import Assessment, Decision
            return Decision("allow", Assessment(source="test"))
        def _cache_get(self, h): return None

    class Reg:
        def for_ip(self, ip):
            class D: id = None
            return D()

    hd = DNSHandler(s, Det(), Reg(), db)
    hd.shadow = True
    hd.categories = st
    async def fwd(data, tcp):
        return DNSRecord.parse(data).reply().pack()
    hd.forward = fwd
    ask = lambda n: [str(a.rdata) for a in DNSRecord.parse(asyncio.run(hd.handle(DNSRecord.question(n).pack(), "192.168.1.50"))).rr]
    assert ask("stats.g.doubleclick.net") == ["0.0.0.0"]
    assert ask("example.org") == []
    db.add_override("doubleclick.net", "allow", None, None)
    assert ask("stats.g.doubleclick.net") == []                              # the household allow wins
    assert st.totals()["ads"] == 1


def test_switches_replicate(app, tmp_path):
    c, db, h = app
    c.post("/api/admin/categories/adult", json={"enabled": True})
    exp = c.app.state.admin["export"]()
    assert [x["category"] for x in exp["categories"]] == ["adult"]
    os.environ["GUARDIAN_NODE_NAME"] = "other-node"
    from tests.test_api import client as _c
    other = tmp_path / "other"; other.mkdir()
    c2, _ = _c.__wrapped__(other)
    assert c2.app.state.admin["import"](exp, "peer:test")["replicated"]["categories"] == 1
    assert c2.app.state.categories.enabled == {"adult", "tv_scams"}      # tv_scams is on by default everywhere
    assert c2.app.state.admin["import"](exp, "peer:test")["replicated"]["categories"] == 0
    assert c2.app.state.categories.import_("junk") == 0


def test_tv_scams_on_by_default_bundled_and_matches(tmp_path):
    s = _store(tmp_path)
    assert "tv_scams" in CATEGORIES and CATEGORIES["tv_scams"]["url"] is None
    assert "tv_scams" in s.enabled                                       # on by default, no switch needed
    assert s.info["tv_scams"]["entries"] >= 60
    assert s.match("netflix-billing-renew.com") == "tv_scams"            # a real listed host
    assert s.match("www.roku-activate-help.example") == "tv_scams"       # regex: roku...activate
    assert s.match("disney-plus-renew-billing.example") == "tv_scams"    # regex: disney...renew/billing
    assert s.match("example.org") is None and s.match("netflix.com") is None   # no action word: not matched
    assert TV_SCAMS_RE.search("firetv-activate.example") and not TV_SCAMS_RE.search("netflix.com")
    # the household can turn it off; the explicit "off" row then wins over the default-on
    s.set_enabled("tv_scams", False)
    assert "tv_scams" not in s.enabled
    s._load_state()
    assert "tv_scams" not in s.enabled                                   # reload still sees the off row


def test_list_hash_pin_refuses_poisoned_update(tmp_path):
    import httpx
    # baseline well above MIN_ENTRIES so a >30% drop still clears the min-entries floor and reaches the pin check
    good = "\n".join(["0.0.0.0 doubleclick.net"] + [f"0.0.0.0 ad{i}.example-ads.net" for i in range(2000)])
    shrunk = "\n".join(["0.0.0.0 doubleclick.net"] + [f"0.0.0.0 ad{i}.example-ads.net" for i in range(1300)])  # >30% drop, still >1000
    essential = good + "\n0.0.0.0 raw.githubusercontent.com\n"
    state = {"text": good}
    s = _store(tmp_path, lambda r: httpx.Response(200, text=state["text"]))
    assert asyncio.run(s.refresh("ads"))["ok"]                                     # first download pins
    s.set_enabled("ads", True)
    assert s.match("doubleclick.net") == "ads"
    # a changed list that lost most entries is refused; the previous copy stays
    state["text"] = shrunk
    r = asyncio.run(s.refresh("ads"))
    assert r["ok"] is False and r.get("refused") and "fell" in r["error"]
    assert s.match("ad1999.example-ads.net") == "ads"                              # old list still in force
    pin = [c for c in s.view() if c["key"] == "ads"][0]["pin"]
    assert pin and pin["refused"] is True
    # a changed list that injects an essential host is refused too
    state["text"] = good                                                           # re-accept the good list (same hash)
    asyncio.run(s.refresh("ads"))
    state["text"] = essential
    r2 = asyncio.run(s.refresh("ads"))
    assert r2["ok"] is False and "node needs" in r2["error"]
