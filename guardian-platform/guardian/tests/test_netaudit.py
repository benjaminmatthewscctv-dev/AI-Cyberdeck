"""Router audit (#16/#17): unconfigured is clean; a fake UniFi client drives the checks and SSID lines."""
import httpx
import pytest

from features_harness import DEV, build
from guardian.guardian_features import netaudit
from guardian.guardian_features.netaudit import NetAudit, build_checks
from guardian.guardian_features.store import Store

CLIENTS = {"data": [
    {"mac": "2C:AA:8E:AA:BB:CC", "name": "Porch Camera", "network": "LAN", "essid": "Home"},
    {"mac": "AA:BB:CC:DD:EE:01", "name": "Laptop", "network": "LAN", "essid": "Home"},
    {"mac": "AA:BB:CC:DD:EE:02", "name": "Guest Phone", "network": "Guest", "is_guest": True, "essid": "Home-Guest"},
]}
SETTINGS = {"data": {"guest_network_isolation": False, "upnp_enabled": True, "wan_admin": True,
                     "firmware_current": False, "port_forwards": [{"name": "cam", "fwd_network": "IoT"}]}}


def _unifi(monkeypatch):
    monkeypatch.setenv("UNIFI_URL", "https://unifi.example")
    monkeypatch.setenv("UNIFI_API_KEY", "k")
    monkeypatch.setenv("UNIFI_SITE", "default")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/clients"):
            return httpx.Response(200, json=CLIENTS)
        if req.url.path.endswith("/settings"):
            return httpx.Response(200, json=SETTINGS)
        return httpx.Response(404)
    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_build_checks_plain_english():
    checks = {c["id"]: c for c in build_checks(
        {"guest_isolation": True, "upnp": False, "wan_admin": False, "firmware_current": True},
        [])}
    assert all(c["ok"] for c in checks.values())
    bad = {c["id"]: c for c in build_checks(
        {"guest_isolation": False, "upnp": True, "wan_admin": True, "firmware_current": False},
        [{"name": "cam", "to_iot": True}])}
    assert not any(c["ok"] for c in bad.values())
    assert bad["no_iot_port_forwards"]["ok"] is False and "camera" in bad["no_iot_port_forwards"]["fix"].lower()


def test_unconfigured_is_clean(tmp_path, monkeypatch):
    monkeypatch.delenv("UNIFI_URL", raising=False)
    monkeypatch.delenv("UNIFI_API_KEY", raising=False)
    store = Store(tmp_path / "n.db")
    a = NetAudit(store)
    assert a.configured() is False
    st = a.status()
    assert st["configured"] is False and st["router_checks"] == [] and "UNIFI" in st["how"]


async def test_configured_audit_reads_checks_and_ssid(tmp_path, monkeypatch):
    store = Store(tmp_path / "n.db")
    a = NetAudit(store, client_factory=_unifi(monkeypatch))
    assert a.configured() is True
    st = await a.run()
    ids = {c["id"]: c["ok"] for c in st["router_checks"]}
    assert ids == {"guest_isolation_on": False, "upnp_off": False, "wan_admin_off": False,
                   "firmware_current": False, "no_iot_port_forwards": False}
    # #17: the camera on the main network is a gap; its SSID/network is available by MAC
    assert any("camera" in g["message"].lower() and "main network" in g["message"].lower() for g in st["gaps"])
    place = a.ssid_for("2c:aa:8e:aa:bb:cc")
    assert place and place["network"] == "LAN" and place["ssid"] == "Home"
    assert netaudit.summary(store, "home")["router"]["failing"] == 5


def test_route_admin_only_run_and_either_read(tmp_path, monkeypatch):
    monkeypatch.delenv("UNIFI_URL", raising=False)
    monkeypatch.delenv("UNIFI_API_KEY", raising=False)
    c, admin, store, sent, deps, (audit,) = build(tmp_path, netaudit)
    assert c.get("/api/f/net/audit", headers=DEV).json()["configured"] is False      # device may read
    assert admin.get("/api/f/net/audit").status_code == 200                           # admin may read
    assert c.post("/api/f/net/audit/run", headers=DEV).status_code == 401             # run is admin only
    assert admin.post("/api/f/net/audit/run").json()["configured"] is False
