"""Part 6: Guardian's own home WireGuard tunnel. Fake wg runner, fake service probe, fake public-IP lookup: no network,
no system changes."""
import base64
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from features_harness import DAD, DEV, build
from guardian.config import Settings
from guardian.db import DB
from guardian.guardian_features import tunnel as tmod
from guardian.pipeline import DeviceRegistry
from guardian.wireguard import generate_keypair, public_from_private


class FakeWG:
    """Stands in for wg.exe. Records every call; answers `show` from the fields below."""

    def __init__(self):
        self.calls = []
        self.psk_seen = []
        self.listening = True
        self.handshakes = {}            # public key -> unix ts (0 = never)
        self.transfer = {}              # public key -> (rx, tx)
        self.fail_set = False

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:1] == ["set"]:
            if "preshared-key" in args:
                p = Path(args[args.index("preshared-key") + 1])
                self.psk_seen.append((p, p.read_text().strip()))
            return (1, "Unable to access interface") if self.fail_set else (0, "")
        if args[:1] == ["show"]:
            if not self.listening:
                return 1, "Unable to access interface: The system cannot find the file specified."
            what = args[2]
            if what == "listen-port":
                return 0, "51820\n"
            if what == "latest-handshakes":
                return 0, "".join(f"{k}\t{v}\n" for k, v in self.handshakes.items())
            if what == "transfer":
                return 0, "".join(f"{k}\t{rx}\t{tx}\n" for k, (rx, tx) in self.transfer.items())
        return 1, "unknown"


def _fakes(t, wg=None, installed=True, service=(True, True), ip="81.2.69.142", fw="True|Allow|Any"):
    wg = wg or FakeWG()
    lookups = []

    async def lookup():
        lookups.append(1)
        return ip
    t.wg, t.wg_exists, t.service_probe, t.ip_lookup = wg, (lambda: installed), (lambda: service), lookup
    t.firewall_probe = lambda: fw                    # never runs PowerShell in tests
    t.env = lambda k: ""
    t._ip_cache = None
    t._fw_cache = None
    return wg, lookups


@pytest.fixture
def tun(tmp_path):
    s = Settings(data_dir=Path(tmp_path), lan_subnets="192.168.1.0/24", dns_binds=["192.168.1.32", "127.0.0.1"],
                 dns_bind="192.168.1.32")
    gdb = DB(":memory:")
    reg = DeviceRegistry(gdb, s)
    linked = [{"device": "moms-phone", "kind": "phone", "name": "Mom's Pixel", "last_seen": 1},
              {"device": "dads-phone", "kind": "phone", "name": "Ben's Fold", "last_seen": 1}]
    c, admin, store, sent, deps, res = build(tmp_path, tmod, extra_deps={
        "settings": s, "guardian_db": gdb, "registry": reg, "linked_devices": lambda h: linked})
    t = deps["app"].state.tunnel
    wg, lookups = _fakes(t)
    return SimpleNamespace(c=c, admin=admin, store=store, t=t, wg=wg, lookups=lookups, gdb=gdb, reg=reg, dir=tmp_path / "tunnel")


def _pub():
    return generate_keypair()[1]


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("value,expect", [
    ("home.example.ui.com", "home.example.ui.com"), ("  Home.Example.UI.com. ", "home.example.ui.com"),
    ("81.2.69.142", "81.2.69.142"), ("2001:4860:4860::8888", "2001:4860:4860::8888"), ("", ""),
])
def test_endpoint_validation_accepts(value, expect):
    assert tmod.validate_endpoint(value) == expect


@pytest.mark.parametrize("value", ["https://home.example.com", "home.example.com:51820", "192.168.1.32", "10.66.66.1",
                                   "100.101.188.108", "localhost", "nas.local", "router.lan", "bad_name.example.com",
                                   "-x.example.com", "two words.com", "home.example.com/path", "1.2.3"])
def test_endpoint_validation_refuses(value):
    with pytest.raises(ValueError) as e:
        tmod.validate_endpoint(value)
    assert str(e.value) and "Traceback" not in str(e.value)


def test_names_are_one_line_and_cannot_inject_conf_lines():
    assert tmod.clean_name("Ben's Fold\n[Peer]\nAllowedIPs = 0.0.0.0/0") == "Ben's Fold Peer AllowedIPs 0.0.0.0/0"
    assert len(tmod.clean_name("x" * 200)) == tmod.NAME_MAX


# ---------------------------------------------------------------- key + conf
def test_server_key_once_and_conf_layout(tun):
    r = tun.admin.get("/api/admin/tunnel/config-path")
    assert r.status_code == 200
    path = Path(r.json()["path"])
    assert path == (tun.dir / "guardian-home.conf").resolve() and path.exists()
    key1 = (tun.dir / "server.key").read_text().strip()
    tun.admin.get("/api/admin/tunnel/config-path")
    assert (tun.dir / "server.key").read_text().strip() == key1           # generated once
    text = path.read_text()
    assert f"PrivateKey = {key1}" in text and "Address = 10.66.66.1/24" in text and "ListenPort = 51820" in text
    assert "[Peer]" not in text
    assert tun.c.get("/api/admin/tunnel/config-path").status_code == 401
    assert tun.c.get("/api/admin/tunnel/config-path", headers=DEV).status_code == 401   # a phone is not an admin


# ---------------------------------------------------------------- enroll
def test_enroll_shape_device_registry_conf_and_live_apply(tun):
    pub = _pub()
    r = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": pub})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    d = r.json()
    assert set(d) >= {"address", "dns", "endpoint", "server_public_key", "preshared_key", "allowed_ips", "keepalive",
                      "home_networks", "name", "ready"}
    assert d["address"] == "10.66.66.2/32" and d["dns"] == "10.66.66.1" and d["keepalive"] == 25
    assert d["allowed_ips"] == ["0.0.0.0/0", "::/0"]
    assert d["endpoint"] == "81.2.69.142:51820"                            # detected public IP (fake lookup)
    assert d["home_networks"] == {"lan_subnet": "192.168.1.0/24", "guardian_lan_ip": "192.168.1.32",
                                  "gateway_hint": "192.168.1.1"}
    assert d["name"] == "Mom's Pixel (away)" and d["ready"] is True and "reason" not in d
    assert d["api_urls"] == ["http://10.66.66.1:8080", "http://192.168.1.32:8080"]
    assert d["local_endpoint"] == "192.168.1.32:51820" and d["lan_ok"] is True and d["lan_ok_checked"] is True
    priv = (tun.dir / "server.key").read_text().strip()
    assert d["server_public_key"] == public_from_private(priv)
    assert len(base64.b64decode(d["preshared_key"])) == 32

    # Guardian's devices table + registry: lookups from 10.66.66.2 are this phone's
    dev = tun.reg.for_ip("10.66.66.2")
    assert dev.name == "Mom's Pixel (away)" and dev.id is not None
    row = tun.gdb.get_device(dev.id)
    assert row["kind"] == "wireguard" and row["wg_public_key"] == pub

    # conf file
    conf = (tun.dir / "guardian-home.conf").read_text()
    assert f"PublicKey = {pub}" in conf and f"PresharedKey = {d['preshared_key']}" in conf
    assert "AllowedIPs = 10.66.66.2/32" in conf and "# Mom's Pixel (away)" in conf

    # applied live through wg.exe with the preshared key in a file that is gone afterwards
    sets = [c for c in tun.wg.calls if c[0] == "set"]
    assert sets[-1][:4] == ["set", "guardian-home", "peer", pub] and sets[-1][-2:] == ["allowed-ips", "10.66.66.2/32"]
    psk_path, psk_text = tun.wg.psk_seen[-1]
    assert psk_text == d["preshared_key"] and not psk_path.exists()
    assert not list(tun.dir.glob("*.psk")) and not list(tun.dir.glob(".*tmp*"))


def test_second_phone_next_ip_and_reenroll_replaces_peer(tun):
    a = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": _pub()}).json()
    b = tun.c.post("/api/f/tunnel/enroll", headers=DAD, json={"public_key": _pub(), "name": "Ben's Fold"}).json()
    assert a["address"] == "10.66.66.2/32" and b["address"] == "10.66.66.3/32" and b["name"] == "Ben's Fold (away)"
    first_dev = tun.reg.for_ip("10.66.66.2").id

    new = _pub()
    tun.wg.calls.clear()
    a2 = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": new}).json()
    assert a2["address"] == "10.66.66.2/32" and a2["preshared_key"] != a["preshared_key"]
    assert tun.store.q("SELECT COUNT(*) AS n FROM tunnel_peers")[0]["n"] == 2
    conf = (tun.dir / "guardian-home.conf").read_text()
    assert conf.count("[Peer]") == 2 and f"PublicKey = {new}" in conf and a2["preshared_key"] in conf
    assert a["preshared_key"] not in conf
    assert ["set", "guardian-home", "peer"] == tun.wg.calls[0][:3] and tun.wg.calls[0][-1] == "remove"
    assert tun.reg.for_ip("10.66.66.2").id == first_dev                   # same device row, same attribution
    assert len([d for d in tun.gdb.list_devices() if d["kind"] == "wireguard"]) == 2


def test_enroll_refuses_bad_or_borrowed_keys(tun):
    for bad in ("", "not-a-key", "A" * 44, base64.b64encode(b"x" * 16).decode()):
        r = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": bad})
        assert r.status_code == 400 and "key" in r.json()["detail"]
    pub = _pub()
    assert tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": pub}).status_code == 200
    r = tun.c.post("/api/f/tunnel/enroll", headers=DAD, json={"public_key": pub})
    assert r.status_code == 409
    server_pub = tun.t.server_public()
    assert tun.c.post("/api/f/tunnel/enroll", headers=DAD, json={"public_key": server_pub}).status_code == 400
    assert tun.c.post("/api/f/tunnel/enroll", json={"public_key": _pub()}).status_code == 401


def test_enroll_works_before_setup_and_says_what_is_missing(tun):
    _fakes(tun.t, installed=False)
    d = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": _pub()}).json()
    assert d["ready"] is False and "setup-tunnel.ps1" in d["reason"]
    assert not [c for c in tun.wg.calls if c[0] == "set"]                 # no wg.exe: conf only
    assert "[Peer]" in (tun.dir / "guardian-home.conf").read_text()


def test_live_apply_failure_keeps_the_peer(tun):
    tun.wg.fail_set = True
    r = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": _pub()})
    assert r.status_code == 200 and "[Peer]" in (tun.dir / "guardian-home.conf").read_text()
    assert not list(tun.dir.glob("*.psk")) and not list(tun.dir.glob(".*.psk"))


# ---------------------------------------------------------------- status
def test_status_device_and_admin_views(tun):
    pub = _pub()
    tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": pub})
    tun.wg.handshakes[pub] = 1_800_000_000
    tun.wg.transfer[pub] = (1234, 5678)
    me = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert me["ready"] is True and me["endpoint"] == "81.2.69.142:51820" and me["endpoint_is_dns"] is False
    assert me["port"] == 51820 and me["service_installed"] is True and me["listening"] is True
    assert me["me"] == {"id": 1, "name": "Mom's Pixel (away)", "address": "10.66.66.2/32",
                        "last_handshake": 1_800_000_000, "rx": 1234, "tx": 5678}
    assert "peers" not in me
    other = tun.c.get("/api/f/tunnel/status", headers=DAD).json()
    assert other["me"] is None
    adm = tun.admin.get("/api/f/tunnel/status").json()
    assert "me" not in adm and [p["name"] for p in adm["peers"]] == ["Mom's Pixel (away)"]
    assert "preshared" not in str(adm) and pub not in str(adm)
    assert tun.c.get("/api/f/tunnel/status").status_code == 401
    assert len(tun.lookups) == 1                                           # public IP cached (10 minutes)


def test_status_uses_tunnel_endpoint_setting_without_lookup(tun):
    tun.t.env = lambda k: "Home.Example.UI.com" if k == "TUNNEL_ENDPOINT" else ""
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["endpoint"] == "home.example.ui.com:51820" and s["endpoint_is_dns"] is True and s["ready"] is True
    assert tun.lookups == []


@pytest.mark.parametrize("installed,service,listening,ip,words", [
    (False, (False, False), False, "81.2.69.142", "setup-tunnel.ps1"),
    (True, (False, False), False, "81.2.69.142", "setup script has not been run"),
    (True, (True, False), False, "81.2.69.142", "installed but not running"),
    (True, (True, True), True, None, "home address"),
])
def test_status_reason_names_the_missing_step(tun, installed, service, listening, ip, words):
    wg = FakeWG()
    wg.listening = listening
    _fakes(tun.t, wg=wg, installed=installed, service=service, ip=ip)
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["ready"] is False and words in s["reason"]
    assert s["service_installed"] is service[0] and s["listening"] is listening


def test_dns_on_tunnel_address_is_part_of_ready(tun):
    app = tun.c.app
    app.state.dns_handler = SimpleNamespace(listeners={"192.168.1.32:53": True})
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["ready"] is False and "not listening on 10.66.66.1" in s["reason"]
    app.state.dns_handler = SimpleNamespace(listeners={"192.168.1.32:53": True, "10.66.66.1:53": False})
    item = _run(tun.t.quick_item())
    assert item["ok"] is False and item["action"]["kind"] == "restart"
    app.state.dns_handler = SimpleNamespace(listeners={"192.168.1.32:53": True, "10.66.66.1:53": True})
    assert tun.c.get("/api/f/tunnel/status", headers=DEV).json()["ready"] is True


def test_offline_server_never_looks_up_the_public_ip(tun):
    tun.t.settings.offline = True
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["ready"] is False and tun.lookups == []


# ---------------------------------------------------------------- remove
def test_remove_me_and_admin_remove(tun):
    pa, pb = _pub(), _pub()
    tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": pa})
    tun.c.post("/api/f/tunnel/enroll", headers=DAD, json={"public_key": pb})
    assert tun.c.delete("/api/f/tunnel/me", headers=DEV).json() == {"removed": True}
    assert tun.c.delete("/api/f/tunnel/me", headers=DEV).json() == {"removed": False}
    assert ["set", "guardian-home", "peer", pa, "remove"] in tun.wg.calls
    assert tun.reg.for_ip("10.66.66.2").id is None
    conf = (tun.dir / "guardian-home.conf").read_text()
    assert pa not in conf and pb in conf

    pid = tun.admin.get("/api/f/tunnel/status").json()["peers"][0]["id"]
    assert tun.c.delete(f"/api/admin/tunnel/peers/{pid}").status_code == 401
    assert tun.c.delete(f"/api/admin/tunnel/peers/{pid}", headers=DAD).status_code == 401
    assert tun.admin.delete(f"/api/admin/tunnel/peers/{pid}").json() == {"removed": True}
    assert tun.admin.delete(f"/api/admin/tunnel/peers/{pid}").status_code == 404
    assert "[Peer]" not in (tun.dir / "guardian-home.conf").read_text()
    assert not [d for d in tun.gdb.list_devices() if d["kind"] == "wireguard"]
    # a freed address is handed out again
    assert tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": _pub()}).json()["address"] == "10.66.66.2/32"


# ---------------------------------------------------------------- quick setup item + summary
def _run(coro):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coro)


def test_quick_item_steps(tun):
    _fakes(tun.t, installed=False)
    item = _run(tun.t.quick_item())
    assert item["id"] == "tunnel" and item["title"] == "Home protection when away"
    assert item["ok"] is None and "setup-tunnel.ps1" in item["detail"]

    wg, _ = _fakes(tun.t, ip=None)
    item = _run(tun.t.quick_item())
    assert item["ok"] is False and item["action"] == {"kind": "settings", "key": "DUCKDNS_DOMAIN", "label": "Add a free home name"}

    wg, _ = _fakes(tun.t)
    item = _run(tun.t.quick_item())
    assert item["ok"] is True and "Ready on the PC" in item["detail"] and "can change" in item["detail"]
    assert item["action"]["key"] == "TUNNEL_ENDPOINT"

    pub = _pub()
    tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": pub})
    tun.t.env = lambda k: "home.example.ui.com" if k == "TUNNEL_ENDPOINT" else ""
    item = _run(tun.t.quick_item())
    assert item["ok"] is False and "forward UDP port 51820" in item["detail"] and "action" not in item
    wg.handshakes[pub] = int(tun.t.now()) - 30
    item = _run(tun.t.quick_item())
    assert item["ok"] is True and "1 phone set up" in item["detail"] and "just now" in item["detail"]
    assert "can change" not in item["detail"]
    assert tmod.summary(tun.store, "home") == {"phones": 1}


# ---------------------------------------------------------------- the real app
@pytest.fixture
def app_client(tmp_path, monkeypatch):
    from guardian.api import Context, create_app
    from guardian.feeds import FeedStore
    from guardian.llm import LLMJudge
    from guardian.notify import Notifier
    from guardian.pipeline import Detector
    from guardian.wireguard import WireGuardManager
    from guardian.guardian_addons import quicksetup as qmod
    monkeypatch.delenv("GUARDIAN_ENV_FILE", raising=False)
    for k in qmod.ALLOWED:
        monkeypatch.delenv(k, raising=False)
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    s = Settings(data_dir=Path(tmp_path), offline=True, admin_password="correct horse", session_secret="x" * 64,
                 public_host="home.example.net", lan_subnets="192.168.1.0/24", wg_enabled=False, testing_phase=True,
                 dns_binds=["192.168.1.32", "127.0.0.1"], dns_bind="192.168.1.32")
    db = DB(":memory:")
    http = httpx.AsyncClient()
    feeds, notifier = FeedStore(s), Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    reg = DeviceRegistry(db, s)
    app = create_app(Context(s, db, det, reg, WireGuardManager(s, db), feeds, notifier))
    c = TestClient(app)
    envfile = tmp_path / "server.env"
    envfile.write_text("DATA_DIR=x\n")
    app.state.quicksetup.env_path_override = envfile
    return c, db, reg, envfile


def test_real_app_enroll_attribution_quick_setup_and_setting(app_client):
    c, db, reg, envfile = app_client
    t = c.app.state.tunnel
    wg, _ = _fakes(t)
    t.env = lambda k: os.environ.get(k, "")
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": "Ben's Fold", "kind": "phone"}).json()["token"]
    h = {"authorization": f"Bearer {tok}"}
    c.cookies.clear()
    pub = _pub()
    d = c.post("/api/f/tunnel/enroll", headers=h, json={"public_key": pub}).json()
    # offline server and no TUNNEL_ENDPOINT: enrolled, but not ready, with the step to take
    assert d["address"] == "10.66.66.2/32" and d["name"] == "Ben's Fold (away)" and d["endpoint"] is None
    assert d["ready"] is False and "home address" in d["reason"]
    assert reg.for_ip("10.66.66.2").name == "Ben's Fold (away)"
    assert c.get("/api/admin/tunnel/config-path").status_code == 401

    c.post("/api/login", json={"password": "correct horse"})
    p = c.get("/api/admin/tunnel/config-path").json()["path"]
    assert p.endswith("guardian-home.conf") and Path(p).parent == (Path(str(t.dir))).resolve()

    # the home address is an allow-listed, validated setting
    r = c.post("/api/admin/quick/settings", json={"key": "TUNNEL_ENDPOINT", "value": "192.168.1.32"})
    assert r.status_code == 400 and "home-network address" in r.json()["detail"]
    r = c.post("/api/admin/quick/settings", json={"key": "TUNNEL_ENDPOINT", "value": "Home.Example.UI.com"})
    assert r.status_code == 200 and "TUNNEL_ENDPOINT=home.example.ui.com" in envfile.read_text()
    row = next(s for s in c.get("/api/admin/quick/settings").json() if s["key"] == "TUNNEL_ENDPOINT")
    assert row["set"] is True and row["hint"] == "home.example.ui.com" and row["kind"] == "host" and row["pending"] is True

    by = {i["id"]: i for i in c.get("/api/admin/quick/status").json()}
    assert by["tunnel"]["title"] == "Home protection when away" and by["tunnel"]["ok"] is False
    assert by["tunnel"]["action"]["key"] == "DUCKDNS_DOMAIN"         # the free home name is the suggested fix

    os.environ["TUNNEL_ENDPOINT"] = "home.example.ui.com"       # what the restart would load
    try:
        by = {i["id"]: i for i in c.get("/api/admin/quick/status").json()}
        assert by["tunnel"]["ok"] is False and "forward UDP port 51820" in by["tunnel"]["detail"]
        assert c.get("/api/f/tunnel/status", headers=h).json()["endpoint"] == "home.example.ui.com:51820"
    finally:
        del os.environ["TUNNEL_ENDPOINT"]
    fam = c.get("/api/f/family").json()
    assert fam["tunnel"] == {"phones": 1}
    assert c.delete("/api/f/tunnel/me", headers=h).json() == {"removed": True}
    assert reg.for_ip("10.66.66.2").id is None


# ---- free home name (DuckDNS) kept current by Guardian
def test_duckdns_name_becomes_the_endpoint_and_is_updated(tmp_path):
    import asyncio
    from guardian.guardian_features import tunnel as tmod
    from guardian.guardian_features.store import Store
    t = tmod.Tunnel(Store(), tmp_path)
    env = {"DUCKDNS_DOMAIN": "Smith-Home.duckdns.org", "DUCKDNS_TOKEN": "0a1b2c3d-0000-4000-8000-000000000000"}
    t.env = lambda k: env.get(k, "")
    calls = []

    async def fetch(url, params):
        calls.append((url, dict(params)))
        return "OK"
    t.ddns_fetch = fetch
    assert asyncio.run(t.endpoint()) == ("smith-home.duckdns.org", "duckdns")
    res = asyncio.run(t.ddns_update())
    assert res["ok"] and calls[0][0] == tmod.DUCKDNS_UPDATE and calls[0][1]["domains"] == "smith-home"
    env["TUNNEL_ENDPOINT"] = "home.example.net"          # an explicit address still wins
    assert asyncio.run(t.endpoint()) == ("home.example.net", "setting")

    async def refuse(url, params):
        return "KO"
    t.ddns_fetch = refuse
    assert asyncio.run(t.ddns_update())["ok"] is False


def test_duckdns_domain_validation():
    from guardian.guardian_features.tunnel import clean_duckdns_domain
    assert clean_duckdns_domain("Smith-Home") == "smith-home"
    assert clean_duckdns_domain("smith-home.duckdns.org") == "smith-home"
    for bad in ("https://smith.duckdns.org", "smith home", "-smith", ""):
        try:
            clean_duckdns_domain(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


# ---------------------------------------------------------------- local network mode (straight over the home Wi-Fi)
@pytest.mark.parametrize("info,ok", [
    ("True|Allow|Any", True), ("True|Allow|LocalSubnet", True), ("True|Allow|192.168.1.0/24", True),
    ("True|Allow|192.168.0.0/16,10.66.66.0/24", True), ("True|Allow|192.168.1.1-192.168.1.254", False),
    ("True|Allow|192.168.1.0-192.168.1.255", True), ("True|Allow|10.66.66.0/24", False),
    ("False|Allow|Any", False), ("True|Block|Any", False), ("missing", False), (None, None), ("garbage", None),
])
def test_firewall_rule_reading(info, ok):
    assert tmod.firewall_allows_lan(info, "192.168.1.0/24") is ok


def test_status_carries_local_endpoint_and_lan_check(tun):
    calls = []
    tun.t.firewall_probe = lambda: calls.append(1) or "True|Allow|10.66.66.0/24"     # the LAN is not allowed in
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["local_endpoint"] == "192.168.1.32:51820" and s["lan_ok"] is False and s["lan_ok_checked"] is True
    tun.c.get("/api/f/tunnel/status", headers=DEV)
    assert calls == [1]                                                     # read once, cached 10 minutes


def test_lan_check_unknown_is_assumed_ok_and_says_so(tun):
    tun.t.firewall_probe = lambda: None                                     # not Windows / PowerShell failed
    d = tun.c.post("/api/f/tunnel/enroll", headers=DEV, json={"public_key": _pub()}).json()
    assert d["lan_ok"] is True and d["lan_ok_checked"] is False and d["local_endpoint"] == "192.168.1.32:51820"

    def boom():
        raise OSError("no powershell")
    tun.t.firewall_probe, tun.t._fw_cache = boom, None
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["lan_ok"] is True and s["lan_ok_checked"] is False


def test_no_lan_address_means_no_local_endpoint(tun):
    tun.t.settings.dns_binds, tun.t.settings.dns_bind = ["127.0.0.1"], "127.0.0.1"
    s = tun.c.get("/api/f/tunnel/status", headers=DEV).json()
    assert s["local_endpoint"] is None and s["lan_ok"] is False
