"""Corrections loop, network watch, DNS-bypass canary, remote-tool alerts, database copies."""
import asyncio
import os
import sqlite3

import pytest
from dnslib import RCODE, DNSRecord

from guardian.backup import backup_db
from guardian.guardian_addons import cues
from guardian.guardian_addons.netwatch import NetWatch, is_private, parse_neighbours

WIN = """
Interface: 192.168.1.32 --- 0x9
  Internet Address      Physical Address      Type
  192.168.1.1           a4-2b-b0-11-22-33     dynamic
  192.168.1.184         2c-cf-67-aa-bb-cc     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
"""
LINUX = """192.168.1.1 dev eth0 lladdr a4:2b:b0:11:22:33 REACHABLE
192.168.1.50 dev eth0 lladdr da:a1:19:00:00:01 STALE
192.168.1.77 dev eth0  FAILED
10.9.9.9 dev tailscale0 lladdr 02:00:00:00:00:09 REACHABLE
"""


@pytest.fixture
def app(tmp_path):
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    tok = c.post("/api/devices/tokens", json={"name": "Mom's phone", "kind": "phone"}).json()["token"]
    yield c, db, {"Authorization": f"Bearer {tok}"}
    cues.set_muted([])
    cues.set_extra([])


# ---------------------------------------------------------------- corrections
def test_false_alarm_report_mutes_a_phrase_everywhere(app):
    c, db, h = app
    assert c.post("/api/corrections", json={"kind": "call", "verdict": "false_alarm"}).status_code == 401
    assert c.post("/api/corrections", json={"kind": "fax", "verdict": "false_alarm"}, headers=h).status_code == 400
    s = cues.CallState(); s.feed("please stay on the phone while i grab a pen")
    assert "secrecy" in s.hits
    r = c.post("/api/corrections", headers=h, json={"kind": "call", "verdict": "false_alarm", "score": s.score, "cues": ["secrecy", "nonsense"],
               "evidence": ["stay on the phone"], "note": "It was my sister, call her on 334-555-0142", "build": "0.1.0 (build 10)"}).json()
    item = c.get("/api/admin/corrections").json()["items"][0]
    assert item["id"] == r["id"] and item["cues"] == ["secrecy"] and "[PHONE]" in item["note"] and "334-555-0142" not in "\n".join(db.conn.iterdump())
    assert c.post(f"/api/admin/corrections/{r['id']}", json={"action": "mute", "phrase": "something else"}).status_code == 400
    assert c.post(f"/api/admin/corrections/{r['id']}", json={"action": "mute", "phrase": "Stay on the  phone"}).status_code == 200
    s = cues.CallState(); s.feed("please stay on the phone while i grab a pen")
    assert "secrecy" not in s.hits                                   # the node stops counting it
    s = cues.CallState(); s.feed("do not tell your family and stay on the line")
    assert "secrecy" in s.hits                                       # nothing wider was muted
    assert c.get("/api/calls/cues", headers=h).json()["muted"] == ["stay on the phone"]       # phones pick it up
    mine = c.get("/api/corrections/mine", headers=h).json()["items"][0]
    assert mine["status"] == "applied" and "Muted" in mine["resolution"]
    assert c.post("/api/admin/corrections/mutes", json={"phrase": "stay on the phone", "on": False}).json()["muted"] == []
    s = cues.CallState(); s.feed("please stay on the phone")
    assert "secrecy" in s.hits                                       # and it is reversible


def test_missed_scam_becomes_a_tactics_proposal_and_problems_get_resolved(app):
    c, db, h = app
    r = c.post("/api/corrections", headers=h, json={"kind": "call", "verdict": "missed", "note": "He said my grandson had been in a wreck"}).json()
    assert c.post(f"/api/admin/corrections/{r['id']}", json={"action": "propose", "phrase": "your grandson has been in a wreck"}).status_code == 400
    ok = c.post(f"/api/admin/corrections/{r['id']}", json={"action": "propose", "phrase": "your grandson has been in a wreck", "signal": "family_emergency"})
    assert ok.status_code == 200 and ok.json()["item"]["status"] == "applied"
    assert any(p["phrase"] == "your grandson has been in a wreck" for p in c.app.state.tactics.list("proposed"))
    p = c.post("/api/corrections", headers=h, json={"kind": "app", "verdict": "problem", "note": "Listen along froze after the call ended"}).json()
    assert c.post(f"/api/admin/corrections/{p['id']}", json={"action": "resolve", "note": "Fixed in build 11"}).json()["item"]["resolution"] == "Fixed in build 11"
    assert c.post(f"/api/admin/corrections/{p['id']}", json={"action": "explode"}).status_code == 400
    v = c.get("/api/admin/corrections").json()
    assert v["counts"]["open"] == 0 and v["counts"]["missed"] == 1 and v["counts"]["problem"] == 1
    assert c.get("/api/admin/corrections?status=open").json()["items"] == []


def test_corrections_and_mutes_replicate(app, tmp_path):
    c, db, h = app
    r = c.post("/api/corrections", headers=h, json={"kind": "message", "verdict": "false_alarm", "evidence": ["final notice"]}).json()
    c.post(f"/api/admin/corrections/{r['id']}", json={"action": "mute", "phrase": "final notice"})
    exp = c.app.state.admin["export"]()
    cues.set_muted([])
    os.environ["GUARDIAN_NODE_NAME"] = "other-node"
    from tests.test_api import client as _c
    other = tmp_path / "other"; other.mkdir()
    c2, _ = _c.__wrapped__(other)
    assert c2.app.state.admin["import"](exp, "peer:test")["replicated"]["corrections"] == {"corrections": 1, "muted": 1}
    assert "final notice" in cues.MUTED and c2.app.state.corrections.get(r["id"])["status"] == "applied"
    assert c2.app.state.admin["import"](exp, "peer:test")["replicated"]["corrections"] == {"corrections": 0, "muted": 0}
    assert c2.app.state.corrections.import_("junk") == {"corrections": 0, "muted": 0}


# ---------------------------------------------------------------- network watch
def test_neighbour_tables_parse_on_both_systems():
    assert parse_neighbours(WIN) == [("192.168.1.1", "a4:2b:b0:11:22:33"), ("192.168.1.184", "2c:cf:67:aa:bb:cc")]
    assert parse_neighbours(LINUX) == [("192.168.1.1", "a4:2b:b0:11:22:33"), ("192.168.1.50", "da:a1:19:00:00:01"), ("10.9.9.9", "02:00:00:00:00:09")]
    assert is_private("da:a1:19:00:00:01") and not is_private("a4:2b:b0:11:22:33")


def test_new_device_alerts_once_after_the_baseline():
    table, sent = [LINUX], []
    nw = NetWatch(sqlite3.connect(":memory:"), "192.168.1.0/24", reader=lambda: table[0], notify=lambda t, m: sent.append(m))
    assert nw.scan() == {"ok": True, "seen": 2, "new": 0} and sent == []           # baseline; the tailnet address is not the LAN
    table[0] = LINUX + "192.168.1.90 dev eth0 lladdr 3c:5a:b4:de:ad:01 REACHABLE\n"
    assert nw.scan()["new"] == 1 and len(sent) == 1 and "192.168.1.90" in sent[0]
    assert nw.scan()["new"] == 0 and len(sent) == 1
    assert nw.devices()[0]["state"] == "new" and nw.summary() == {"devices": 3, "new": 1}
    assert nw.label("3c:5a:b4:de:ad:01", "Living room TV", None) and nw.summary()["new"] == 0
    assert nw.devices()[0]["name"] in ("Living room TV", "") and not nw.label("00:00:00:00:00:00", "x", None)
    assert nw.forget("3c:5a:b4:de:ad:01") and not nw.forget("3c:5a:b4:de:ad:01")
    bad = NetWatch(sqlite3.connect(":memory:"), "192.168.1.0/24", reader=lambda: (_ for _ in ()).throw(OSError("no arp")))
    assert bad.scan() == {"ok": False, "error": "no arp"}


def test_network_admin_routes_and_dashboard(app):
    c, db, h = app
    nw = c.app.state.netwatch
    nw.reader = lambda: LINUX
    assert c.post("/api/admin/network/scan").json()["seen"] == 2
    nw.reader = lambda: LINUX + "192.168.1.91 dev eth0 lladdr 3c:5a:b4:de:ad:02 REACHABLE\n"
    c.post("/api/admin/network/scan")
    v = c.get("/api/admin/network").json()
    assert v["summary"] == {"devices": 3, "new": 1} and v["devices"][0]["mac"] == "3c:5a:b4:de:ad:02"
    assert c.get("/api/circle/dashboard", headers=h).json()["network"] == {"devices": 3, "new": 1}
    assert c.post("/api/admin/network/3c:5a:b4:de:ad:02", json={"trusted": True}).status_code == 200
    assert c.post("/api/admin/network/not-a-mac", json={"trusted": True}).status_code == 400
    assert c.delete("/api/admin/network/3c:5a:b4:de:ad:02").status_code == 200
    c.post("/api/logout")
    assert c.get("/api/admin/network").status_code == 401


# ---------------------------------------------------------------- DNS bypass
def _ask(handler, name):
    return DNSRecord.parse(asyncio.run(handler.handle(DNSRecord.question(name).pack(), "192.168.1.50")))


def test_browser_canary_and_optional_doh_refusal(app):
    c, db, h = app
    from guardian.dns_server import DNSHandler
    ctx_s = c.app.state.netwatch and None
    from guardian.config import Settings
    from guardian.config import parse_nets
    s = Settings(offline=True)
    s.allowed_client_nets = parse_nets("192.168.0.0/16")

    class Det:
        stopped_count = 0
        async def decide(self, q, d):
            from guardian.pipeline import Assessment, Decision
            return Decision("allow", Assessment(source="test"))
        def _cache_get(self, h): return None

    class Reg:
        def for_ip(self, ip): return object()

    hd = DNSHandler(s, Det(), Reg(), db)
    hd.shadow = False
    async def fwd(data, tcp):
        r = DNSRecord.parse(data).reply(); return r.pack()
    hd.forward = fwd
    assert _ask(hd, "use-application-dns.net").header.rcode == RCODE.NXDOMAIN
    assert _ask(hd, "dns.google").header.rcode == RCODE.NOERROR                # off unless asked for
    s.block_dns_bypass = True
    assert _ask(hd, "dns.google").header.rcode == RCODE.NXDOMAIN
    assert _ask(hd, "example.com").header.rcode == RCODE.NOERROR
    hd.shadow = True                                                           # shadow mode never refuses
    assert _ask(hd, "use-application-dns.net").header.rcode == RCODE.NOERROR


# ---------------------------------------------------------------- remote tool -> circle
def test_remote_tool_session_alerts_the_circle(app):
    c, db, h = app
    r = c.post("/api/ingest/session", headers=h, json={"household": "p_household1", "kind": "desktop", "tags": ["remote_tool_installed", "urgency"],
               "sequence": "R", "score": 70, "indicators": []})
    assert r.status_code == 200, r.text
    reqs = c.get("/api/circle", headers=h).json()["requests"]
    assert len(reqs) == 1 and reqs[0]["alert"] is True and reqs[0]["kind"] == "other" and "Remote-control" in reqs[0]["summary"]
    c.post("/api/ingest/session", headers=h, json={"household": "p_household1", "kind": "desktop", "tags": ["urgency"], "sequence": "U", "score": 70, "indicators": []})
    assert len(c.get("/api/circle", headers=h).json()["requests"]) == 1          # no remote tool, no alert


# ---------------------------------------------------------------- database copies
def test_daily_database_copy_keeps_a_week(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t(x)"); conn.execute("INSERT INTO t VALUES (42)"); conn.commit()
    for i in range(9):
        (tmp_path / f"guardian-2026010{i}.db").write_bytes(b"old")
    new = backup_db(conn, tmp_path)
    assert new and sqlite3.connect(new).execute("SELECT x FROM t").fetchone() == (42,)
    assert backup_db(conn, tmp_path) is None                                    # once a day
    assert len(list(tmp_path.glob("guardian-*.db"))) == 7 and not list(tmp_path.glob("*.tmp"))
