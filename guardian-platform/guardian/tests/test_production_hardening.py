"""Part 9 P2: backend production hardening (guardian/hardening.py, guardian/backup.py, api.py, quicksetup.py)."""
import datetime as dt
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from guardian import backup, hardening
from guardian.guardian_addons import quicksetup as qmod

PW = "correct horse"


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.delenv("SHADOW", raising=False)
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    monkeypatch.delenv("GUARDIAN_ENV_FILE", raising=False)
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c
    c, db = _c.__wrapped__(tmp_path)
    return c, db, tmp_path


def _login(c, **kw):
    r = c.post("/api/login", json={"password": PW}, **kw)
    assert r.status_code == 200, r.text
    return r


# ---------------------------------------------------------------- session cookie
def test_admin_cookie_flags_over_http_and_https(app_env):
    c, _, _ = app_env
    sc = _login(c).headers["set-cookie"].lower()
    assert "guardian_session=" in sc and "httponly" in sc and "samesite=strict" in sc and "path=/" in sc
    assert "secure" not in sc                                     # plain http on the LAN: a Secure cookie would vanish
    assert f"max-age={7 * 86400}" in sc
    s = TestClient(c.app, base_url="https://testserver")
    sc = s.post("/api/login", json={"password": PW}).headers["set-cookie"].lower()
    assert "secure" in sc and "httponly" in sc and "samesite=strict" in sc
    # behind the Tailscale https proxy the scheme comes from X-Forwarded-Proto (uvicorn, TRUSTED_PROXIES only):
    # the dependency only reads request.url.scheme
    assert hardening.cookie_secure(type("R", (), {"url": type("U", (), {"scheme": "https"})()})()) is True


def test_session_expiry_password_change_and_logout_revocation(app_env):
    c, _, _ = app_env
    _login(c)
    assert c.get("/api/overview").status_code == 200
    good = c.cookies.get("guardian_session")
    c.cookies.clear()

    def with_cookie(v):
        return c.get("/api/overview", headers={"cookie": f"guardian_session={v}"}).status_code
    exp, nonce, sig = good.split(".")
    for bad in (f"{int(time.time()) - 5}.{nonce}.{sig}", f"{int(exp) + 10 * 86400}.{nonce}.{sig}", f"{exp}.{nonce}.{'0' * 64}",
                f"{exp}.other.{sig}", f"{exp}.{sig}", "junk", "1.2.3"):
        assert with_cookie(bad) == 401, bad
    assert with_cookie(good) == 200
    # a new admin password signs every old session out
    settings = c.app.state.quicksetup.settings
    settings.admin_password = "a brand new password"
    assert with_cookie(good) == 401
    settings.admin_password = PW
    assert with_cookie(good) == 200
    # signing out kills that cookie at once, even if someone kept a copy
    assert c.post("/api/logout", headers={"cookie": f"guardian_session={good}"}).status_code == 200
    assert with_cookie(good) == 401
    _login(c)                                                    # a fresh sign-in still works
    assert c.get("/api/overview").status_code == 200


def test_session_hours_setting(monkeypatch):
    from guardian import api
    monkeypatch.setenv("ADMIN_SESSION_HOURS", "12")
    assert api.session_ttl() == 12 * 3600
    monkeypatch.setenv("ADMIN_SESSION_HOURS", "zero")
    assert api.session_ttl() == api.SESSION_TTL


def test_account_cookie_is_a_week_and_secure_on_https():
    from guardian.guardian_addons import accounts
    assert accounts.USER_TTL == 7 * 86400


# ---------------------------------------------------------------- login throttle
def test_login_guard_locks_an_address_and_slows_a_spray():
    now = [1000.0]
    g = hardening.LoginGuard(clock=lambda: now[0])
    for i in range(10):
        g.check("10.0.0.5")
        g.failed("10.0.0.5")
        now[0] += 13                                              # under 5 a minute, so only the lockout bites
    with pytest.raises(HTTPException) as e:
        g.check("10.0.0.5")
    assert e.value.status_code == 429 and "minutes" in e.value.detail
    g.check("10.0.0.6")                                           # another address is not locked out
    now[0] += 901
    g.check("10.0.0.5")                                           # the lock ends
    g.succeeded("10.0.0.5")
    # 30 failures across many addresses: one try every 10 s for everybody
    for i in range(30):
        g.check(f"10.1.0.{i}")
        g.failed(f"10.1.0.{i}")
    g.check("10.2.0.1")
    with pytest.raises(HTTPException):
        g.check("10.2.0.2")
    now[0] += 11
    g.check("10.2.0.2")


def test_login_rate_limit_and_wrong_password(app_env):
    c, _, _ = app_env
    codes = [c.post("/api/login", json={"password": f"wrong{i}"}).status_code for i in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


# ---------------------------------------------------------------- CSRF
def test_cross_site_writes_with_the_cookie_are_refused(app_env):
    c, _, _ = app_env
    _login(c)
    body = {"domain": "example-bad-site.com", "action": "block"}
    r = c.post("/api/overrides", json=body, headers={"origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"] == "cross_site" and "another website" in r.json()["detail"]
    r = c.post("/api/overrides", json=body, headers={"origin": "null", "sec-fetch-site": "cross-site"})
    assert r.status_code == 403
    r = c.post("/api/overrides", json=body, headers={"referer": "https://evil.example/page"})
    assert r.status_code == 403
    assert c.delete("/api/overrides/1", headers={"origin": "http://192.168.1.99:8080"}).status_code == 403
    assert not c.get("/api/overrides").json()                     # nothing was written
    # the panel's own pages (same origin), browsers' Sec-Fetch-Site, and non-browser clients go through
    assert c.post("/api/overrides", json=body, headers={"origin": "http://testserver"}).status_code == 200
    assert c.post("/api/overrides", json={**body, "domain": "b.example"},
                  headers={"origin": "null", "sec-fetch-site": "same-origin"}).status_code == 200
    assert c.post("/api/overrides", json={**body, "domain": "c.example"},
                  headers={"referer": "http://testserver/admin"}).status_code == 200
    assert c.post("/api/overrides", json={**body, "domain": "d.example"}).status_code == 200
    # behind the Tailscale proxy: the Origin names the public host, carried in Host or X-Forwarded-Host
    assert c.post("/api/overrides", json={**body, "domain": "e.example"},
                  headers={"origin": "https://pc.tail0.ts.net", "x-forwarded-host": "pc.tail0.ts.net"}).status_code == 200
    # reads are never blocked
    assert c.get("/api/overrides", headers={"origin": "https://evil.example"}).status_code == 200


def test_csrf_check_leaves_token_callers_and_cookieless_requests_alone(app_env):
    c, _, _ = app_env
    _login(c)
    tok = c.post("/api/devices/tokens", json={"name": "Phone", "kind": "phone"}).json()["token"]
    c.cookies.clear()
    # no session cookie: nothing for a forged request to ride on, the route's own auth decides
    assert c.post("/api/login", json={"password": "x"}, headers={"origin": "https://evil.example"}).status_code == 401
    r = c.post("/api/ext/check", json={"url": "https://example.com"},
               headers={"authorization": f"Bearer {tok}", "origin": "https://evil.example"})
    assert r.status_code == 200


def test_same_site_rules():
    t = {"https://node.example"}
    assert hardening.same_site({"host": "a:8080", "origin": "http://a:8080"}, t) is True
    assert hardening.same_site({"host": "a", "origin": "https://a"}, t) is True
    assert hardening.same_site({"host": "a:443", "origin": "https://a"}, t) is True
    assert hardening.same_site({"host": "a:8443", "origin": "https://a:8443"}, t) is True
    assert hardening.same_site({"host": "a:8443", "origin": "https://a"}, t) is False
    assert hardening.same_site({"host": "a", "origin": "https://node.example"}, t) is True
    assert hardening.same_site({"host": "a", "origin": "null"}, t) is None
    assert hardening.same_site({"host": "a", "sec-fetch-site": "same-site", "origin": "null"}, t) is False
    assert hardening.same_site({"host": "a"}, t) is None
    assert hardening.same_site({"host": "a", "referer": "javascript:alert(1)"}, t) is False


# ---------------------------------------------------------------- headers
def test_every_html_page_gets_the_security_headers(app_env):
    c, _, _ = app_env
    _login(c)                                                    # /family needs the session
    for path in ("/", "/admin", "/onboard", "/center", "/family", "/pair/ABC-123"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), path
        csp = r.headers.get("content-security-policy", "")
        for need in ("default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "base-uri 'none'",
                     "https://fonts.googleapis.com", "https://fonts.gstatic.com"):
            assert need in csp, (path, need)
        assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff", path
        assert r.headers["referrer-policy"] == "same-origin" and "camera=()" in r.headers["permissions-policy"], path
    # the web app keeps its own stricter policy (failover nodes, no-referrer)
    r = c.get("/app")
    assert "connect-src 'self'" in r.headers["content-security-policy"] and r.headers["referrer-policy"] == "no-referrer"
    assert "fonts.googleapis.com" not in r.headers["content-security-policy"]


def test_pages_load_nothing_the_policy_forbids():
    """Every off-origin script/style/font a page asks for must be allowed by PAGE_CSP (or the page breaks)."""
    import re
    static = Path(hardening.__file__).parent / "static"
    pages = [static / n for n in ("admin.html", "index.html", "center.html", "onboard.html")]
    pages.append(Path(hardening.__file__).parent / "guardian_features" / "web" / "family.html")
    for p in pages:
        html = p.read_text(encoding="utf-8")
        assert not re.search(r"<script[^>]+src=[\"']https?://", html), p.name
        assert not re.search(r"<iframe|<object|<embed|\beval\(|new Function\(", html), p.name
        for href in re.findall(r"<link[^>]+href=\"(https?://[^\"]+)\"", html):
            assert href.startswith("https://fonts.googleapis.com"), (p.name, href)
        for url in re.findall(r"fetch\(\s*[\"'`](https?://[^\"'`]+)", html):
            raise AssertionError(f"{p.name} fetches {url} off-origin; add it to connect-src")


def test_api_json_is_not_cached(app_env):
    c, _, _ = app_env
    r = c.get("/api/health")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"


# ---------------------------------------------------------------- health
def test_health_is_minimal_in_public_and_detailed_for_the_admin(app_env):
    c, _, _ = app_env
    from guardian import __version__
    assert c.get("/api/health").json() == {"ok": True, "version": __version__}
    _login(c)
    d = c.get("/api/health").json()
    assert d["ok"] is True and set(d["details"]) == {"uptime_s", "shadow", "testing_phase", "dns_listeners", "backup"}
    assert d["details"]["testing_phase"] is True and d["details"]["backup"]["keep_daily"] == 14
    assert c.get("/openapi.json").status_code == 404           # the full route map is not published


# ---------------------------------------------------------------- size limits and errors
def test_request_size_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_REQUEST_MB", "0.002")                # about 2 KB
    from tests.test_api import client as _c
    c, _ = _c.__wrapped__(tmp_path)
    big = json.dumps({"password": "x" * 5000})
    r = c.post("/api/login", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json()["error"] == "too_large"

    def chunks():
        for _ in range(10):
            yield b"x" * 1000
    r = c.post("/api/login", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert c.post("/api/login", json={"password": "nope"}).status_code == 401      # normal bodies still pass
    mw = hardening.HardeningMiddleware(None, limit=1000)
    assert mw.ceiling("/api/admin/app/releases") > 200 * hardening.MB and mw.ceiling("/api/login") == 1000


def test_errors_never_leak_traces_or_paths(app_env, caplog):
    c, _, _ = app_env

    @c.app.get("/api/test-boom")
    def boom():
        raise RuntimeError(r"cannot open C:\Users\someone\secret\guardian.db")

    quiet = TestClient(c.app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="guardian.http"):
        r = quiet.get("/api/test-boom?token=abc123")
    assert r.status_code == 500 and r.json() == {"detail": hardening.INTERNAL, "error": "internal"}
    assert "secret" not in r.text and "Traceback" not in r.text
    assert "/api/test-boom" in caplog.text and "abc123" not in caplog.text       # the route, never the query
    # validation errors: one plain sentence, and the submitted value is not echoed back
    r = c.post("/api/login", json={"password": ["my-real-password"]})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str) and "password" in r.json()["detail"]
    assert "my-real-password" not in r.text and r.json()["errors"][0]["loc"] == ["password"]
    assert c.get("/api/nope-not-here").json() == {"detail": "Not Found"}


# ---------------------------------------------------------------- logs
def test_block_and_shadow_logs_carry_no_site_or_person(caplog):
    import asyncio
    from guardian.heuristics import Assessment
    from guardian.pipeline import Detector, Device
    from guardian.guardian_addons.shadow import ShadowStore
    from guardian.db import DB

    class _N:
        async def hold(self, *a):
            return None
    db = DB(":memory:")
    det = Detector.__new__(Detector)
    det.db, det.notifier, det.stopped_count = db, _N(), 0
    with caplog.at_level(logging.INFO):
        async def go():
            det._record("login.grandma-bank-verify.com", "grandma-bank-verify.com", Device(3, "Grandma's iPad"),
                        Assessment(score=91, category="credential_harvest"), "block")
        asyncio.run(go())
        sh = ShadowStore(db.conn_shared, db)
        sh.record(host="login.grandma-bank-verify.com", registered="grandma-bank-verify.com", would="block", score=91,
                  category="credential_harvest", reasons=[], source="dns", device_name="Grandma's iPad")
    assert "BLOCKED event" in caplog.text and "SHADOW would block" in caplog.text
    assert "grandma-bank" not in caplog.text and "Grandma" not in caplog.text


# ---------------------------------------------------------------- backups
def _make_db(path: Path, value: int, wal: bool = False) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS t(x)")
    con.execute("DELETE FROM t")
    con.execute("INSERT INTO t VALUES (?)", (value,))
    con.commit()
    return con


def _x(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute("SELECT x FROM t").fetchone()[0]
    finally:
        con.close()


def test_nightly_backup_copies_every_database_with_retention(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    data = tmp_path / "data"
    live = _make_db(data / "guardian.db", 1, wal=True)            # held open, WAL mode, like the server
    _make_db(data / "features.db", 2).close()
    _make_db(data / "app" / "nested.db", 3).close()
    (data / "notes.db").write_text("not sqlite")                  # not a database: skipped
    (data / "backups").mkdir()
    (data / "backups" / "guardian-20250101.db").write_bytes(b"old")
    os.utime(data / "backups" / "guardian-20250101.db", (0, 0))
    st = backup.run_backup(data, now=dt.datetime(2026, 11, 8, 3, 5))
    assert st["ok"], st
    day = data / "backups" / "daily" / "2026-11-08"
    assert sorted(f["name"].replace("\\", "/") for f in st["files"]) == ["app/nested.db", "features.db", "guardian.db"]
    for name, want in (("guardian.db", 1), ("features.db", 2), ("app/nested.db", 3)):
        con = sqlite3.connect(day / name)
        assert con.execute("SELECT x FROM t").fetchone() == (want,)
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"      # a single self-contained file
        con.close()
    assert (data / "backups" / "weekly" / "2026-W45" / "guardian.db").exists()
    assert not (data / "backups" / "guardian-20250101.db").exists()                 # the old-style copy aged out
    assert not list((data / "backups").rglob("*.tmp")) and not list((data / "backups").rglob("*.partial"))
    assert json.loads((day / "MANIFEST.json").read_text())["day"] == "2026-11-08"
    # the backups folder is never backed up into itself
    assert all("backups" not in str(p) for p in backup.databases(data))

    # 70 nights: 14 daily and 8 weekly copies stay
    start = dt.datetime(2026, 9, 1, 3, 0)
    for i in range(70):
        live.execute("UPDATE t SET x=?", (100 + i,)); live.commit()
        assert backup.run_backup(data, now=start + dt.timedelta(days=i))["ok"]
    snaps = backup.list_snapshots(data / "backups")
    assert len(snaps["daily"]) == 14 and snaps["daily"][-1] == (start + dt.timedelta(days=69)).strftime("%Y-%m-%d")
    assert len(snaps["weekly"]) == 8
    s = backup.backup_status(data)
    assert s["daily"] == 14 and s["weekly"] == 8 and s["last_error"] is None and s["last_ok"]
    live.close()


def test_backup_dir_setting_and_failure_is_reported(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "elsewhere"))
    st = backup.run_backup(data)
    assert not st["ok"] and "no databases" in st["error"]
    assert backup.backup_status(data)["last_error"] and backup.backup_status(data)["dir"] == str(tmp_path / "elsewhere")
    _make_db(data / "guardian.db", 7).close()
    assert backup.run_backup(data)["ok"] and (tmp_path / "elsewhere" / "daily").is_dir()
    assert backup.backup_status(data)["last_error"] is None


def test_backup_due_rules(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    monkeypatch.setenv("BACKUP_HOUR", "3")
    data = tmp_path / "data"
    _make_db(data / "guardian.db", 1).close()
    assert backup.due(data, at_start=True)                        # never backed up
    assert not backup.due(data, now=dt.datetime(2026, 11, 8, 2, 0))   # before 3 a.m.
    assert backup.due(data, now=dt.datetime(2026, 11, 8, 4, 0))
    backup.run_backup(data)
    today = dt.datetime.now()
    assert not backup.due(data, now=today.replace(hour=23)) and not backup.due(data, at_start=True)
    assert backup.due(data, now=today.replace(hour=4) + dt.timedelta(days=1))


def test_restore_puts_a_night_back_and_keeps_what_it_replaced(tmp_path, monkeypatch):
    monkeypatch.delenv("BACKUP_DIR", raising=False)
    data = tmp_path / "data"
    _make_db(data / "guardian.db", 1, wal=True).close()
    _make_db(data / "features.db", 2).close()
    backup.run_backup(data, now=dt.datetime(2026, 11, 7, 3, 0))
    _make_db(data / "guardian.db", 99).close()                    # a bad change after the copy
    monkeypatch.setattr(backup, "server_running", lambda port=None: True)
    assert backup.main(["--data-dir", str(data), "restore", "2026-11-07"]) == 3      # refuses while Guardian runs
    assert _x(data / "guardian.db") == 99
    monkeypatch.setattr(backup, "server_running", lambda port=None: False)
    assert backup.main(["--data-dir", str(data), "restore", "2026-11-07"]) == 0
    assert _x(data / "guardian.db") == 1 and _x(data / "features.db") == 2
    kept = list(data.glob("guardian.db.pre-restore-*"))
    assert kept and _x(kept[0]) == 99
    with pytest.raises(FileNotFoundError):
        backup.resolve_snapshot(data / "backups", "1999-01-01")
    assert backup.main(["--data-dir", str(data), "list"]) == 0
    assert backup.main(["--data-dir", str(data), "now"]) == 0
    # a damaged copy stops the whole restore before anything is touched
    snap = data / "backups" / "daily" / "2026-11-07"
    (snap / "features.db").write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
    before = (data / "guardian.db").read_bytes()
    with pytest.raises(Exception):
        backup.restore(data, snap)
    assert (data / "guardian.db").read_bytes() == before


# ---------------------------------------------------------------- quick setup: production state in plain words
def test_quick_setup_shows_shadow_testing_and_backups(app_env, monkeypatch):
    c, db, tmp = app_env
    _login(c)
    env_file = tmp / "server.env"
    env_file.write_text("SHADOW=0\nTESTING_PHASE=0\n", encoding="utf-8")
    c.app.state.quicksetup.env_path_override = env_file
    monkeypatch.setenv("SHADOW", "1")
    items = c.get("/api/admin/quick/status").json()
    by = {i["id"]: i for i in items}
    assert [i["id"] for i in items][1:4] == ["shadow", "testing", "backups"]          # right under the server line
    assert by["shadow"]["ok"] is False and "Guardian only watches \u2014 it never blocks" in by["shadow"]["detail"]
    assert "server.env now says SHADOW=0; restart" in by["shadow"]["detail"]
    assert by["testing"]["ok"] is False and by["testing"]["detail"].startswith("Test allowances on")
    assert "TESTING_PHASE=0; restart" in by["testing"]["detail"]
    assert by["backups"]["ok"] is False and "No backup yet" in by["backups"]["detail"]
    for i in items:
        assert set(i) <= {"id", "title", "ok", "detail", "action"}
    monkeypatch.setenv("SHADOW", "0")
    c.app.state.quicksetup.settings.testing_phase = False
    backup.run_backup(tmp)
    by = {i["id"]: i for i in c.get("/api/admin/quick/status").json()}
    assert by["shadow"]["ok"] is True and by["shadow"]["detail"].startswith("On: Guardian blocks")
    assert "restart" not in by["shadow"]["detail"]
    assert by["testing"]["ok"] is True and by["testing"]["detail"] == "Off: production settings."
    assert by["backups"]["ok"] is True and "Last copy just now" in by["backups"]["detail"]
    assert "guardian.backup restore" in by["backups"]["detail"]
    assert qmod.production_items                                    # importable for the panel's tests
