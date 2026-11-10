"""Part 5 quick setup: hook registration, one-tap browser link, write-only settings, test alert, restart, checklist, page."""
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from guardian.guardian_addons import quicksetup as qmod

ENV_TEXT = ("# Guardian server settings\r\n"
            "DATA_DIR=E:\\Guardian\\sentinel\\data\r\n"
            "\r\n"
            "# alerts\r\n"
            "NTFY_URL=https://old.example/old-topic\r\n"
            "SHADOW=1\r\n"
            "NTFY_URL=https://dupe.example/ignored\r\n"
            "CALLER_SALT=keep-me\r\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("GUARDIAN_ENV_FILE", raising=False)
    for k in qmod.ALLOWED:
        monkeypatch.delenv(k, raising=False)
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    qs = c.app.state.quicksetup
    envdir = tmp_path / "install"
    envdir.mkdir()
    path = envdir / "server.env"
    path.write_bytes(qmod.BOM + ENV_TEXT.encode())
    qs.env_path_override = path
    return SimpleNamespace(c=c, db=db, qs=qs, path=path, login=login, tokens=c.app.state.addons["tokens"])


ADMIN_ROUTES = [("post", "/api/admin/quick/link-browser", {}), ("get", "/api/admin/quick/status", None),
                ("get", "/api/admin/quick/settings", None), ("post", "/api/admin/quick/settings", {"key": "NTFY_URL", "value": ""}),
                ("post", "/api/admin/quick/test-alert", None), ("post", "/api/admin/quick/restart", {"confirm": "restart"})]


def _call(c, method, url, body):
    return getattr(c, method)(url, json=body) if body is not None else getattr(c, method)(url)


def test_every_admin_route_needs_the_session(env):
    for method, url, body in ADMIN_ROUTES:
        assert _call(env.c, method, url, body).status_code == 401, url
    # a device token is not an admin session
    _, ext = env.tokens.mint("Chrome", "extension")
    for method, url, body in ADMIN_ROUTES:
        r = getattr(env.c, method)(url, json=body, headers={"Authorization": f"Bearer {ext}"}) if body is not None else \
            getattr(env.c, method)(url, headers={"Authorization": f"Bearer {ext}"})
        assert r.status_code == 401, url


def test_hook_registration_needs_an_agent_token(env):
    body = {"machine": "LAPTOP-1", "port": 8377, "secret": "s" * 32}
    assert env.c.post("/api/agent/hook", json=body).status_code == 401
    _, ext = env.tokens.mint("Chrome", "extension")
    _, phone = env.tokens.mint("Phone", "phone")
    for tok in (ext, phone):
        assert env.c.post("/api/agent/hook", json=body, headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    env.login(env.c)            # an admin session is not an agent token either
    assert env.c.post("/api/agent/hook", json=body).status_code == 401
    _, agent = env.tokens.mint("Sentinel", "agent")
    h = {"Authorization": f"Bearer {agent}"}
    assert env.c.post("/api/agent/hook", json=body, headers=h).json() == {"ok": True}
    assert env.c.post("/api/agent/hook", json={**body, "port": 80}, headers=h).status_code == 422
    assert env.c.post("/api/agent/hook", json={**body, "secret": "short"}, headers=h).status_code == 422
    assert env.c.post("/api/agent/hook", json={**body, "secret": "has spaces in it ok?"}, headers=h).status_code == 400
    assert env.c.post("/api/agent/hook", json={**body, "machine": "bad name;"}, headers=h).status_code == 400
    row = env.db.conn_shared.execute("SELECT machine, port, secret FROM agent_hooks").fetchall()
    assert [tuple(r) for r in row] == [("laptop-1", 8377, "s" * 32)]


def _hook(env, machine, port, secret):
    _, agent = env.tokens.mint(f"Sentinel {machine}", "agent")
    assert env.c.post("/api/agent/hook", json={"machine": machine, "port": port, "secret": secret},
                      headers={"Authorization": f"Bearer {agent}"}).status_code == 200
    return agent


def test_link_browser_shape_origin_agent_pick_and_stale_revoke(env):
    env.login(env.c)
    r = env.c.post("/api/admin/quick/link-browser", json={})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    d = r.json()
    assert set(d) == {"server", "token", "agent"}
    assert d["server"] == "http://testserver" and re.match(r"^gd_[A-Za-z0-9_-]{20,200}$", d["token"]) and d["agent"] is None
    dev = env.tokens.lookup(d["token"])
    assert dev.kind == "extension" and dev.name.startswith("Chrome on ")

    a = _hook(env, "desk", 8377, "a" * 32)
    time.sleep(0.01)
    _hook(env, "laptop", 8399, "b" * 32)
    assert env.c.post("/api/admin/quick/link-browser", json={}).json()["agent"] == {"port": 8399, "secret": "b" * 32, "machine": "laptop"}
    assert env.c.post("/api/admin/quick/link-browser", json={"machine": "DESK"}).json()["agent"]["machine"] == "desk"
    assert env.c.post("/api/admin/quick/link-browser", json={"machine": "nope"}).json()["agent"]["machine"] == "laptop"
    # a revoked sentinel's hook is never handed out
    did = env.tokens.lookup(a).id
    env.tokens.revoke(did)
    assert env.c.post("/api/admin/quick/link-browser", json={"machine": "desk"}).json()["agent"]["machine"] == "laptop"

    # the origin the page was loaded from: the browser's Origin when it names this server, else the base URL
    r = env.c.post("/api/admin/quick/link-browser", json={},
                   headers={"host": "laptop-x.tail0.ts.net", "origin": "https://laptop-x.tail0.ts.net"})
    assert r.json()["server"] == "https://laptop-x.tail0.ts.net"
    # another site's page can't mint a link with the admin's cookie (Part 9: CSRF origin check, guardian/hardening.py)
    r = env.c.post("/api/admin/quick/link-browser", json={}, headers={"host": "127.0.0.1:8080", "origin": "https://evil.example"})
    assert r.status_code == 403 and "another website" in r.json()["detail"]
    r = env.c.post("/api/admin/quick/link-browser", json={}, headers={"host": "127.0.0.1:8080"})
    assert r.json()["server"] == "http://127.0.0.1:8080"

    # same name, never checked in -> revoked; one that checked in stays
    t1 = env.c.post("/api/admin/quick/link-browser", json={"name": "Kitchen laptop"}).json()["token"]
    t2 = env.c.post("/api/admin/quick/link-browser", json={"name": "Kitchen laptop"}).json()["token"]
    assert env.tokens.lookup(t1) is None and env.tokens.lookup(t2) is not None       # t2 has now checked in
    t3 = env.c.post("/api/admin/quick/link-browser", json={"name": "Kitchen laptop"}).json()["token"]
    assert env.tokens.lookup(t2) is not None and env.tokens.lookup(t3) is not None


def test_settings_allow_list_refuses_everything_else(env):
    env.login(env.c)
    before = env.path.read_bytes()
    for key in ("SHADOW", "TESTING_PHASE", "DNS_BIND", "API_BIND", "ALLOWED_CLIENT_NETS", "DATA_DIR", "CALLER_SALT",
                "ADMIN_PASSWORD", "SESSION_SECRET", "GUARDIAN_HOUSEHOLD_KEY", "AI_NODE_URL", "nonsense"):
        r = env.c.post("/api/admin/quick/settings", json={"key": key, "value": "1"})
        assert r.status_code == 400 and "can't be changed" in r.json()["detail"], key
    assert env.path.read_bytes() == before
    assert not list(env.path.parent.glob("server.env.bak-*"))
    keys = [s["key"] for s in env.c.get("/api/admin/quick/settings").json()]
    assert keys == list(qmod.ALLOWED) and len(keys) == 34      # Part 10 added GUARDIAN_APPS and OPEN_CLIENT_IPS


@pytest.mark.parametrize("key,value", [
    ("NTFY_URL", "ftp://ntfy.example/topic"), ("NTFY_URL", "not a url"), ("NTFY_URL", "https://"),
    ("DASHBOARD_URL", "https://ok.example\nSHADOW=0"), ("NTFY_TOKEN", "abc\x00def"), ("NTFY_TOKEN", "two words"),
    ("NTFY_TOKEN", '"quoted"'), ("BANK_PARTNER_KEYS", "justasecret"), ("BANK_PARTNER_KEYS", "id:short"),
    ("CARD_PARTNER_KEYS", "p1:goodsecret1,broken"), ("CARD_ADAPTER", "live"), ("UNIFI_SITE", "my site"),
    ("MCP_ALLOWED_ORIGINS", "https://a.example/path"), ("MCP_ALLOWED_ORIGINS", "https://a.example,,"),
    ("UNIFI_API_KEY", "line\rbreak"),
])
def test_values_are_validated(env, key, value):
    env.login(env.c)
    before = env.path.read_bytes()
    r = env.c.post("/api/admin/quick/settings", json={"key": key, "value": value})
    assert r.status_code == 400, (key, value)
    assert env.path.read_bytes() == before


def test_good_values_normalise():
    assert qmod.validate("CARD_ADAPTER", " Processor ") == "processor"
    assert qmod.validate("BANK_PARTNER_KEYS", "bank1 : secret-one-1 , bank2:secret-two-2") == "bank1:secret-one-1,bank2:secret-two-2"
    assert qmod.validate("MCP_ALLOWED_ORIGINS", "https://a.example/, http://b.example:8080") == "https://a.example,http://b.example:8080"
    assert qmod.validate("NTFY_URL", "  ") == ""


def test_settings_are_write_only_and_written_atomically_with_backups(env):
    env.login(env.c)
    secret_topic = "https://ntfy.example/very-private-topic-123"
    r = env.c.post("/api/admin/quick/settings", json={"key": "NTFY_URL", "value": secret_topic})
    assert r.json() == {"ok": True, "key": "NTFY_URL", "set": True, "restart_needed": True}
    raw = env.path.read_bytes()
    assert raw.startswith(qmod.BOM)                                      # byte-order mark kept
    text = raw[3:].decode()
    assert text == ENV_TEXT.replace("NTFY_URL=https://old.example/old-topic", f"NTFY_URL={secret_topic}") \
        .replace("NTFY_URL=https://dupe.example/ignored\r\n", "")         # comments, order and CRLF kept; duplicate gone
    assert qmod.read_env(env.path)["NTFY_URL"] == secret_topic
    baks = list(env.path.parent.glob("server.env.bak-*"))
    assert len(baks) == 1 and baks[0].read_bytes()[3:].decode() == ENV_TEXT
    assert not [p for p in env.path.parent.iterdir() if ".tmp-" in p.name]

    token = "tk_SuperSecretValue987"
    env.c.post("/api/admin/quick/settings", json={"key": "NTFY_TOKEN", "value": token})
    assert env.path.read_bytes()[3:].decode().endswith(f"CALLER_SALT=keep-me\r\nNTFY_TOKEN={token}\r\n")

    got = env.c.get("/api/admin/quick/settings")
    body = got.text
    assert secret_topic not in body and "very-private-topic" not in body and token not in body
    items = {s["key"]: s for s in got.json()}
    assert items["NTFY_URL"]["set"] and items["NTFY_URL"]["hint"] == "ntfy.example" and items["NTFY_URL"]["pending"]
    assert items["NTFY_TOKEN"]["set"] and items["NTFY_TOKEN"]["hint"] == ""
    assert not items["HIBP_API_KEY"]["set"] and items["CARD_ADAPTER"]["choices"] == ["sandbox", "processor"]
    assert set(items["NTFY_URL"]) >= {"key", "label", "help", "set", "hint", "group"}
    status = env.c.get("/api/admin/quick/status").text
    assert secret_topic not in status and token not in status and "very-private-topic" not in status

    # clearing removes the line; keep only the newest five backups
    for i in range(6):
        env.c.post("/api/admin/quick/settings", json={"key": "HIBP_API_KEY", "value": f"hibpkey{i}"})
    r = env.c.post("/api/admin/quick/settings", json={"key": "NTFY_TOKEN", "value": ""})
    assert r.json()["set"] is False
    env_now = qmod.read_env(env.path)
    assert "NTFY_TOKEN" not in env_now and env_now["HIBP_API_KEY"] == "hibpkey5" and env_now["SHADOW"] == "1"
    assert len(list(env.path.parent.glob("server.env.bak-*"))) == 5


def test_env_path_resolution(tmp_path, monkeypatch):
    monkeypatch.delenv("GUARDIAN_ENV_FILE", raising=False)
    install = tmp_path / "sentinel"
    (install / "data").mkdir(parents=True)
    qs = qmod.QuickSetup(SimpleNamespace(data_dir=install / "data"))
    assert qs.env_path() is None                                   # nothing there yet
    (install / "server.env").write_text("A=1\n")
    assert qs.env_path() == (install / "server.env").resolve()     # DATA_DIR's parent (the Windows layout)
    other = tmp_path / "elsewhere.env"
    other.write_text("B=2\n")
    monkeypatch.setenv("GUARDIAN_ENV_FILE", str(other))
    assert qs.env_path() == other                                  # what launch.py loaded wins
    qs.env_path_override = tmp_path / "x.env"
    assert qs.env_path() == tmp_path / "x.env"


def test_saving_without_an_env_file_is_refused_plainly(env):
    env.login(env.c)
    env.qs.env_path_override = None
    r = env.c.post("/api/admin/quick/settings", json={"key": "HIBP_API_KEY", "value": "abcdef123"})
    assert r.status_code == 503 and "server.env" in r.json()["detail"]


def test_test_alert_with_a_fake_notifier(env):
    env.login(env.c)
    r = env.c.post("/api/admin/quick/test-alert").json()           # the test app has no NTFY_URL
    assert r["sent"] is False and "not set up" in r["error"]
    sent = []

    async def fake(title, message):
        sent.append((title, message))
        return True, None
    env.qs.send_push = fake
    assert env.c.post("/api/admin/quick/test-alert").status_code == 429      # one every few seconds
    env.qs.last_test_try = 0
    assert env.c.post("/api/admin/quick/test-alert").json() == {"sent": True}
    assert sent == [("Security Center test", "Test from Guardian: alerts reach this phone.")]
    last = json.loads(env.db.kv_get("quick:last_test"))
    assert last["sent"] is True and time.time() - last["ts"] < 5

    async def broken(title, message):
        raise RuntimeError("boom")
    env.qs.send_push, env.qs.last_test_try = broken, 0
    r = env.c.post("/api/admin/quick/test-alert").json()
    assert r["sent"] is False and r["error"]


def test_restart_with_fake_spawner_and_exit(env):
    env.login(env.c)
    spawned, exited = [], []
    env.qs.spawn = spawned.append
    env.qs.exit = lambda: exited.append(time.time())
    env.qs.windows = False
    r = env.c.post("/api/admin/quick/restart", json={"confirm": "restart"})
    assert r.status_code == 501 and "Windows" in r.json()["detail"] and not spawned

    env.qs.windows = True
    assert env.c.post("/api/admin/quick/restart", json={}).status_code == 400
    assert env.c.post("/api/admin/quick/restart", json={"confirm": "yes"}).status_code == 400
    t0 = time.time()
    r = env.c.post("/api/admin/quick/restart", json={"confirm": "restart"})
    assert r.json() == {"restarting": True, "back_in_s": 15}
    assert len(spawned) == 1
    cmd = spawned[0]
    assert cmd.startswith('cmd.exe /d /s /c "') and "ping -n 4 127.0.0.1 >nul & schtasks /Run /TN guardian-server" in cmd
    assert not exited                                               # not before the reply has gone out
    for _ in range(40):
        if exited:
            break
        time.sleep(0.1)
    assert exited and 0.8 <= exited[0] - t0 < 3.5
    # one restart per minute
    assert env.c.post("/api/admin/quick/restart", json={"confirm": "restart"}).status_code == 429
    assert len(spawned) == 1


def test_restart_that_cannot_start_does_not_exit(env):
    env.login(env.c)
    exited = []

    def no_spawn(cmd):
        raise OSError("no cmd.exe")
    env.qs.spawn, env.qs.exit, env.qs.windows = no_spawn, (lambda: exited.append(1)), True
    r = env.c.post("/api/admin/quick/restart", json={"confirm": "restart"})
    assert r.status_code == 500 and "still running" in r.json()["detail"]
    time.sleep(1.3)
    assert not exited and env.qs.last_restart == 0.0


def test_restart_command_falls_back_to_ensure_running(tmp_path):
    ps1 = tmp_path / "ensure-running.ps1"
    assert "powershell" not in qmod.restart_command(ensure=ps1)
    ps1.write_text("#")
    cmd = qmod.restart_command(ensure=ps1)
    assert f'|| powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{ps1}"' in cmd and cmd.endswith('""')


def test_status_checklist(env):
    env.login(env.c)
    env.c.app.state.dns_handler = SimpleNamespace(listeners={"192.168.1.32:53": True, "127.0.0.1:53": False})
    by = {i["id"]: i for i in env.c.get("/api/admin/quick/status").json()}
    # the file has an alert address the running server never loaded: restart to apply
    assert by["notifications"]["ok"] is False and by["notifications"]["action"]["kind"] == "restart"
    assert by["restart"]["ok"] is False
    env.c.post("/api/admin/quick/settings", json={"key": "NTFY_URL", "value": ""})
    items = env.c.get("/api/admin/quick/status").json()
    assert isinstance(items, list)
    by = {i["id"]: i for i in items}
    for need in ("server", "dns", "notifications", "extension", "sentinel", "phones", "ai", "unifi", "mail", "breach",
                 "bank", "cards", "assistants", "shadow", "certificate"):
        assert need in by, need
    for i in items:
        assert set(i) <= {"id", "title", "ok", "detail", "action"} and i["ok"] in (True, False, None) and i["detail"]
        if "action" in i:
            assert i["action"]["kind"] in ("link_browser", "test_alert", "settings", "restart", "open")
    assert by["server"]["ok"] is True and "Settings file found" in by["server"]["detail"]
    assert by["dns"]["ok"] is False and "1 of 2" in by["dns"]["detail"] and by["dns"]["action"]["kind"] == "restart"
    assert by["notifications"]["ok"] is False and by["notifications"]["action"] == {"kind": "settings", "key": "NTFY_URL", "label": "Add the alert address"}
    assert by["extension"]["ok"] is False and by["extension"]["action"]["kind"] == "link_browser"
    assert by["breach"]["ok"] is None
    assert by["certificate"]["ok"] in (True, False)
    assert "restart" not in by

    # the extension checks in, a sentinel registers its hook, a key is half saved
    _, ext = env.tokens.mint("Chrome", "extension")
    env.tokens.lookup(ext)
    _hook(env, "desk", 8377, "c" * 32)
    env.c.post("/api/admin/quick/settings", json={"key": "UNIFI_URL", "value": "https://192.168.1.1"})
    env.c.app.state.dns_handler = SimpleNamespace(listeners={"192.168.1.32:53": True})
    by = {i["id"]: i for i in env.c.get("/api/admin/quick/status").json()}
    assert by["extension"]["ok"] is True and by["sentinel"]["ok"] is True and "desk" in by["sentinel"]["detail"]
    assert by["dns"]["ok"] is True
    assert by["unifi"]["ok"] is False and "UniFi API key" in by["unifi"]["detail"] and by["unifi"]["action"]["key"] == "UNIFI_API_KEY"
    assert by["restart"]["ok"] is False and by["restart"]["action"]["kind"] == "restart"


# ---------------------------------------------------------------- the admin page
PAGE = Path(__file__).resolve().parents[1] / "guardian" / "static" / "admin.html"


def test_admin_page_has_quick_setup_and_the_link_handshake():
    html = PAGE.read_text(encoding="utf-8")
    nav = re.findall(r'<a href="#(\w+)" data-sec>', html)
    assert nav[0] == "quick" and 'id="quick"' in html
    for text in ("Link this browser", "Send a test alert", "Settings and keys", "Restart Guardian", "Restart Guardian to apply",
                 "Install the extension first", r"E:\salavage\AI-Cyberdeck\guardian-platform\extension"):
        assert text in html, text
    assert "document.documentElement.dataset.guardianExtension" in html
    assert 'window.postMessage({ source: "guardian-admin", type: "link", payload }, location.origin)' in html
    assert 'd.source !== "guardian-extension" || d.type !== "linked"' in html
    assert "ev.source !== window || ev.origin !== location.origin" in html
    assert "/api/admin/quick/link-browser" in html and "/api/health" in html
    quick = html.split("quick setup (Part 5)", 1)[1].split("nav + boot", 1)[0]
    assert "confirm(" not in quick and "alert(" not in quick                     # the confirm step is in the page
    assert "console." not in html and "localStorage" not in html                 # the payload is never logged or kept
    assert not re.search(r"<[^>]+\son[a-z]+\s*=", html)                          # no inline handlers (CSP-safe)
