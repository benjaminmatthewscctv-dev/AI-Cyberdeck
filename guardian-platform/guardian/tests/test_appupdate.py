"""Phone app releases: publish, pick the newest per ABI, download with a device token, peer exchange."""
import hashlib
import json

import httpx

from guardian.guardian_addons.appupdate import version_key

APK = b"PK\x03\x04" + b"\0" * 2048


def _app(tmp_path):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    return c, db, login


def test_version_ordering():
    assert version_key("0.1.0", 3) < version_key("0.1.0", 10) < version_key("0.2", 1) < version_key("1.0.0", 0)


def test_publish_latest_download_delete(tmp_path):
    c, db, login = _app(tmp_path)
    login(c)
    assert c.put("/api/admin/app/releases?version=0.1.0&build=1&abi=arm64-v8a", content=b"nope").status_code == 400
    assert c.put("/api/admin/app/releases?version=bad&build=1&abi=arm64-v8a", content=APK).status_code == 400
    r1 = c.put("/api/admin/app/releases?version=0.1.0&build=1&abi=arm64-v8a&notes=first", content=APK).json()["release"]
    r2 = c.put("/api/admin/app/releases?version=0.1.0&build=2&abi=universal&notes=second", content=APK + b"x").json()["release"]
    assert r1["sha256"] == hashlib.sha256(APK).hexdigest() and r2["build"] == 2
    # same bytes again -> same release, no duplicate
    assert c.put("/api/admin/app/releases?version=9.9.9&build=9&abi=universal", content=APK).json()["release"]["id"] == r1["id"]
    assert len(c.get("/api/admin/app/releases").json()["releases"]) == 2
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/app/latest").status_code == 401
    latest = c.get("/api/app/latest?abi=arm64-v8a", headers=h).json()["release"]
    assert latest["build"] == 2 and latest["abi"] == "universal"          # newest build wins even if universal
    r3 = c.put("/api/admin/app/releases?version=0.1.0&build=2&abi=arm64-v8a", content=APK + b"y").json()["release"]
    assert c.get("/api/app/latest?abi=arm64-v8a", headers=h).json()["release"]["id"] == r3["id"]   # same build: ABI match wins
    assert c.get("/api/app/latest?abi=x86_64", headers=h).json()["release"]["id"] == r2["id"]
    d = c.get(f"/api/app/download/{r3['id']}", headers=h)
    assert d.status_code == 200 and d.content == APK + b"y" and d.headers["x-sha256"] == r3["sha256"]
    assert type(c)(c.app).get(f"/api/app/download/{r3['id']}").status_code == 401     # no session, no token
    assert c.get("/api/admin/app/releases").json()["releases"][0]["downloads"] == 1
    assert c.delete(f"/api/admin/app/releases/{r3['id']}").status_code == 200
    assert c.get(f"/api/app/download/{r3['id']}", headers=h).status_code == 404
    assert c.get("/api/admin/status").json()["app"]["releases"] == 2


def test_releases_travel_with_peer_sync(tmp_path):
    import asyncio
    ca, dba, login = _app(tmp_path / "a")
    login(ca)
    ca.put("/api/admin/app/releases?version=0.1.0&build=5&abi=arm64-v8a&notes=from+A", content=APK)
    tok = ca.post("/api/admin/peers/tokens", json={"name": "b"}).json()["token"]
    assert ca.get("/api/admin/export").json()["app_releases"][0]["build"] == 5
    cb, dbb, loginb = _app(tmp_path / "b")
    loginb(cb)
    from tests.test_security_fixes import _detector_of
    det_b = _detector_of(cb)
    det_b.api_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ca.app), base_url="http://a")
    pid = cb.post("/api/admin/peers", json={"name": "a", "url": "http://a", "token": tok}).json()["id"]
    r = cb.post(f"/api/admin/peers/{pid}/sync").json()["result"]
    assert r["app_releases"] == 1
    rel = cb.get("/api/admin/app/releases").json()["releases"]
    assert rel[0]["build"] == 5 and rel[0]["source"] == "peer:a" and rel[0]["notes"] == "from A"
    assert cb.post(f"/api/admin/peers/{pid}/sync").json()["result"]["app_releases"] == 0     # already have it
    asyncio.run(det_b.api_client.aclose())


def test_signed_manifest_and_pubkey(tmp_path):
    import base64
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from guardian.guardian_addons.appupdate import manifest_bytes
    c, db, login = _app(tmp_path)
    login(c)
    rel = c.put("/api/admin/app/releases?version=0.3.0&build=7&abi=universal&notes=signed", content=APK).json()["release"]
    pk = c.get("/api/app/pubkey").json()                                           # public key, no auth needed
    assert pk["algorithm"] == "ed25519" and pk["public_key"]
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    latest = c.get("/api/app/latest?abi=universal", headers={"Authorization": f"Bearer {tok}"}).json()
    man = latest["manifest"]
    assert man["version"] == "0.3.0" and man["build"] == 7 and man["sha256"] == rel["sha256"]
    # the phone verifies Ed25519 over the canonical bytes of {version, build, sha256}
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pk["public_key"]))
    pub.verify(base64.b64decode(man["signature"]), manifest_bytes(man["version"], man["build"], man["sha256"]))
    # a tampered sha256 fails verification
    import pytest
    with pytest.raises(Exception):
        pub.verify(base64.b64decode(man["signature"]), manifest_bytes(man["version"], man["build"], "c" * 64))


def test_money_app_releases_are_kept_apart(tmp_path):
    """Build 17 splits the phone app in two: Security Center (app "security", every older phone) and Guardian Money.
    A phone only gets its own app's releases, and the Money app's manifest signs its app name too."""
    import base64
    import pytest
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from guardian.guardian_addons.appupdate import manifest_bytes
    c, db, login = _app(tmp_path)
    login(c)
    sec = c.put("/api/admin/app/releases?version=0.3.0&build=17&abi=universal", content=APK).json()["release"]
    mon = c.put("/api/admin/app/releases?version=0.3.0&build=18&abi=universal&app=money", content=APK + b"m").json()["release"]
    assert sec["app"] == "security" and mon["app"] == "money"
    assert c.put("/api/admin/app/releases?version=0.3.0&build=1&abi=universal&app=games", content=APK + b"g").status_code == 400
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    # an older Security Center asks without app=: it never sees the (newer) Money build
    old = c.get("/api/app/latest?abi=arm64-v8a", headers=h).json()
    assert old["release"]["id"] == sec["id"] and "app" not in old["manifest"]
    got = c.get("/api/app/latest?abi=arm64-v8a&app=money", headers=h).json()
    assert got["release"]["id"] == mon["id"] and got["manifest"]["app"] == "money"
    assert c.get("/api/app/latest?app=nope", headers=h).status_code == 400
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(c.get("/api/app/pubkey").json()["public_key"]))
    sig = base64.b64decode(got["manifest"]["signature"])
    pub.verify(sig, manifest_bytes("0.3.0", 18, mon["sha256"], "money"))
    assert manifest_bytes("0.3.0", 18, mon["sha256"], "money") == (
        '{"app":"money","build":18,"sha256":"%s","version":"0.3.0"}' % mon["sha256"]).encode()
    with pytest.raises(Exception):                     # the same signature does not pass as a Security Center release
        pub.verify(sig, manifest_bytes("0.3.0", 18, mon["sha256"]))
    d = c.get(f"/api/app/download/{mon['id']}", headers=h)
    assert d.status_code == 200 and "GuardianMoney-0.3.0" in d.headers["content-disposition"]
    assert c.get("/api/admin/export").json()["app_releases"][0]["app"] in ("security", "money")


def test_release_table_from_before_the_split_is_migrated(tmp_path):
    import sqlite3
    from guardian.guardian_addons.appupdate import ReleaseStore
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE app_releases (id INTEGER PRIMARY KEY, version TEXT NOT NULL, build INTEGER NOT NULL, abi TEXT NOT NULL,"
                 " size INTEGER NOT NULL, sha256 TEXT NOT NULL UNIQUE, notes TEXT NOT NULL DEFAULT '', mandatory INTEGER NOT NULL DEFAULT 0,"
                 " uploaded_at REAL NOT NULL, source TEXT NOT NULL DEFAULT 'upload', downloads INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO app_releases(version, build, abi, size, sha256, uploaded_at) VALUES ('0.2.0', 16, 'universal', 10, 'aa', 1)")
    conn.commit()
    s = ReleaseStore(conn, tmp_path / "app")
    assert s.list()[0]["app"] == "security" and s.latest("arm64-v8a")["build"] == 16 and s.latest("arm64-v8a", "money") is None
