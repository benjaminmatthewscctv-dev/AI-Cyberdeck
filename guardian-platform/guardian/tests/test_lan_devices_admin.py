"""Protected LAN devices from the admin panel: the API with a mode, and the controls on both pages."""
from pathlib import Path

from tests.test_api import client, login  # noqa: F401 - fixtures

STATIC = Path(__file__).resolve().parents[1] / "guardian" / "static"


def test_lan_device_with_strict_mode_is_listed_and_drives_the_registry(client):
    c, db = client
    login(c)
    r = c.post("/api/devices/lan", json={"name": "Ospree TV (Guardian Hub)", "ip": "192.168.1.85", "mode": "strict"})
    assert r.status_code == 200 and r.json()["device_id"]
    devs = c.get("/api/overview").json()["devices"]
    row = next(d for d in devs if d["ip"] == "192.168.1.85")
    assert row["name"] == "Ospree TV (Guardian Hub)" and row["mode"] == "strict" and row["kind"] == "lan"
    ctx = c.app.state.ctx if hasattr(c.app.state, "ctx") else None
    registry = getattr(ctx, "registry", None) if ctx else None
    if registry is None:                               # the registry is reachable through the app's context in create_app
        from guardian.pipeline import DeviceRegistry
        from guardian.config import Settings
        registry = DeviceRegistry(db, Settings(data_dir=Path("."), offline=True, admin_password="x", session_secret="x" * 64))
        registry.reload()
    assert registry.for_ip("192.168.1.85").mode == "strict"
    assert registry.for_ip("192.168.1.85").name == "Ospree TV (Guardian Hub)"
    # mode can be changed afterwards, the way the Network section's select does it
    assert c.patch(f"/api/devices/{row['id']}", json={"mode": "standard"}).status_code == 200
    assert next(d for d in c.get("/api/overview").json()["devices"] if d["ip"] == "192.168.1.85")["mode"] == "standard"


def test_duplicate_and_invalid_ip_are_refused(client):
    c, _ = client
    login(c)
    assert c.post("/api/devices/lan", json={"name": "TV", "ip": "192.168.1.85"}).status_code == 200
    dup = c.post("/api/devices/lan", json={"name": "TV again", "ip": "192.168.1.85"})
    assert dup.status_code == 400 and "already listed" in dup.json()["detail"]
    bad = c.post("/api/devices/lan", json={"name": "TV", "ip": "not-an-ip"})
    assert bad.status_code == 400
    assert c.post("/api/devices/lan", json={"name": "TV", "ip": "192.168.1.86", "mode": "paranoid"}).status_code == 422


def test_pages_carry_the_protection_controls(client):
    c, _ = client
    login(c)
    admin = c.get("/admin").text
    assert "/api/devices/lan" in admin and "/api/devices/${p.id}" in admin           # add, PATCH and DELETE
    assert 'method: "PATCH"' in admin and 'method: "DELETE"' in admin
    assert "lanAddForm" in admin and "DHCP reservation" in admin and "<th>Protection</th>" in admin
    household = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="lan-mode"' in household and 'mode: $("lan-mode").value' in household
