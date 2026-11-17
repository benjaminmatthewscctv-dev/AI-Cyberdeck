"""Part 10: the household's apps (brand.py names, GUARDIAN_APPS tiers, /api/app/catalog) and devices left open
(OPEN_CLIENT_IPS: the DNS filter passes them straight through)."""
import ipaddress
from pathlib import Path

import pytest
from dnslib import QTYPE, RR, A, DNSRecord

from guardian import brand
from guardian.config import Settings, parse_open_clients
from guardian.db import DB
from guardian.dns_server import DNSHandler
from guardian.guardian_addons import quicksetup
from guardian.pipeline import DeviceRegistry

APK = b"PK\x03\x04" + b"\0" * 2048


def _app(tmp_path):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    return c, db, login


# ------------------------------------------------------------------ devices left open
def test_open_list_takes_single_devices_only():
    nets = parse_open_clients("192.168.1.50, 192.168.1.60/30 ; fd00::5")
    assert [str(n) for n in nets] == ["192.168.1.50/32", "192.168.1.60/30", "fd00::5/128"]
    assert parse_open_clients("") == []
    for bad in ("192.168.1.0/24", "0.0.0.0/0", "10.0.0.0/8", "not-an-ip", "127.0.0.1", "::/0"):
        with pytest.raises(ValueError):
            parse_open_clients(bad)
    with pytest.raises(ValueError):
        parse_open_clients(",".join(f"192.168.1.{i}" for i in range(20, 40)))      # more than 16


def test_a_bad_open_list_at_startup_leaves_everything_filtered(monkeypatch):
    from guardian.config import load_settings
    monkeypatch.setenv("OPEN_CLIENT_IPS", "192.168.1.0/24")
    assert load_settings().open_client_nets == []
    monkeypatch.setenv("OPEN_CLIENT_IPS", "192.168.1.50")
    assert [str(n) for n in load_settings().open_client_nets] == ["192.168.1.50/32"]


async def test_open_device_is_passed_straight_through(tmp_path):
    s = Settings(data_dir=Path(tmp_path), offline=True)
    s.open_client_nets = [ipaddress.ip_network("192.168.1.50/32")]
    db = DB(":memory:")
    h = DNSHandler(s, None, DeviceRegistry(db, s), db)
    seen, forwarded = [], []

    async def forward(data, over_tcp):
        req = DNSRecord.parse(data)
        forwarded.append(str(req.q.qname))
        reply = req.reply()
        reply.add_answer(RR(req.q.qname, QTYPE.A, rdata=A("93.184.216.34"), ttl=60))
        return reply.pack()

    h.forward = forward
    h.is_quarantined = lambda ip: True                     # every device paused...
    h.on_query = lambda ip, dom: seen.append(ip)
    q = DNSRecord.question("windows-defender-call-now.live").pack()
    open_reply = DNSRecord.parse(await h.handle(q, "192.168.1.50"))
    assert str(open_reply.rr[0].rdata) == "93.184.216.34"   # ...but the open one is answered by the upstream resolver
    assert forwarded == ["windows-defender-call-now.live."] and seen == [] and h.open_count == 1
    other = DNSRecord.parse(await h.handle(q, "192.168.1.51"))
    assert other.header.rcode == 3 and h.open_count == 1    # its neighbour is still paused (NXDOMAIN)
    # the list never makes Guardian an open resolver for the internet
    s.open_client_nets = [ipaddress.ip_network("8.8.8.8/32")]
    assert DNSRecord.parse(await h.handle(q, "8.8.8.8")).header.rcode == 5


def test_quick_setup_checks_the_new_settings():
    assert quicksetup.validate("OPEN_CLIENT_IPS", " 192.168.1.50 , 192.168.1.51 ") == "192.168.1.50,192.168.1.51"
    assert quicksetup.hint_of("OPEN_CLIENT_IPS", "192.168.1.50") == "192.168.1.50"
    with pytest.raises(ValueError):
        quicksetup.validate("OPEN_CLIENT_IPS", "192.168.1.0/24")
    assert quicksetup.validate("GUARDIAN_APPS", "Money") == "money"
    with pytest.raises(ValueError):
        quicksetup.validate("GUARDIAN_APPS", "games")


# ------------------------------------------------------------------ the household's apps
def test_tiers_and_names(monkeypatch):
    monkeypatch.delenv("GUARDIAN_APPS", raising=False)
    assert brand.enabled_apps() == ("security", "money") and brand.tier() == "both"
    monkeypatch.setenv("GUARDIAN_APPS", "money")
    assert brand.enabled_apps() == ("money",) and not brand.enabled("security")
    monkeypatch.setenv("GUARDIAN_APPS", "typo")                 # never switches an app off by accident
    assert brand.enabled_apps() == ("security", "money")
    assert brand.names()["money"] == "Guardian Money"
    monkeypatch.setenv("BRAND_SECURITY", "Lantern  Watch")
    assert brand.name("security") == "Lantern Watch" and brand.file_stem("security") == "LanternWatch"
    assert brand.APPS["security"]["package"] == "com.guardian.securitycenter"     # the package never follows the name


def test_catalog_and_releases_follow_the_tier(tmp_path, monkeypatch):
    monkeypatch.delenv("GUARDIAN_APPS", raising=False)
    c, db, login = _app(tmp_path)
    login(c)
    c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal", content=APK)
    c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal&app=money", content=APK + b"m")
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/app/catalog").status_code == 401
    cat = c.get("/api/app/catalog", headers=h).json()
    assert [(a["app"], a["enabled"], a["latest"]["build"]) for a in cat["apps"]] == [("security", True, 18), ("money", True, 18)]
    assert cat["apps"][1]["package"] == "com.guardian.money" and cat["tier"] == "both"

    monkeypatch.setenv("GUARDIAN_APPS", "security")             # a Security-only household
    cat = c.get("/api/app/catalog", headers=h).json()
    money = cat["apps"][1]
    assert money["enabled"] is False and money["latest"] is None and cat["enabled"] == ["security"]
    got = c.get("/api/app/latest?app=money", headers=h).json()
    assert got["release"] is None and got["enabled"] is False
    assert c.get("/api/app/latest", headers=h).json()["release"]["build"] == 18

    monkeypatch.setenv("BRAND_SECURITY", "Lantern Watch")
    assert c.get("/api/app/catalog", headers=h).json()["apps"][0]["name"] == "Lantern Watch"
    rid = c.get("/api/app/latest", headers=h).json()["release"]["id"]
    assert "LanternWatch-0.3.0" in c.get(f"/api/app/download/{rid}", headers=h).headers["content-disposition"]


def test_the_same_file_cannot_sit_on_two_apps_channels(tmp_path, monkeypatch):
    """A Money APK uploaded with the wrong app chosen would be offered to every Security Center phone as its update."""
    monkeypatch.delenv("GUARDIAN_APPS", raising=False)
    c, db, login = _app(tmp_path)
    login(c)
    first = c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal&app=money", content=APK)
    assert first.status_code == 200
    again = c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal&app=money", content=APK)
    assert again.status_code == 200 and again.json()["release"]["id"] == first.json()["release"]["id"]   # a repeat is fine
    wrong = c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal", content=APK)           # ...as Security Center
    assert wrong.status_code == 409 and "Guardian Money" in wrong.json()["detail"]
    assert [r["app"] for r in c.get("/api/admin/app/releases").json()["releases"]] == ["money"]
