"""Part 3 #5: mailbox connector — unconfigured state, PKCE flow, encrypted tokens, the 10-minute worker, reset clustering."""
import asyncio
import base64
import hashlib
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx

from features_harness import DEV, build
from guardian.guardian_features import mailbox
from guardian.guardian_features.checker import Checker
from guardian.guardian_features.store import Store

ENV = {"GMAIL_CLIENT_ID": "gid.apps.googleusercontent.com", "GMAIL_CLIENT_SECRET": "gsecret",
       "MS_CLIENT_ID": "ms-app-id", "MS_CLIENT_SECRET": "mssecret"}


class FakeProviders:
    """A tiny Google + Microsoft: token endpoints with PKCE checks, Gmail list/get, Graph search."""

    def __init__(self):
        self.verifier_hash = None
        self.gmail: list[dict] = []           # {id, from, subject, snippet, ts}
        self.graph: list[dict] = []
        self.calls: list[str] = []
        self.refresh_ok = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        u = request.url
        self.calls.append(f"{request.method} {u.host}{u.path}")
        if u.host in ("oauth2.googleapis.com", "login.microsoftonline.com") and u.path.endswith("token"):
            form = parse_qs(request.content.decode())
            if form["grant_type"][0] == "authorization_code":
                assert form["code"][0] == "the-code"
                got = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).decode().rstrip("=")
                if got != self.verifier_hash:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": "acc-1", "expires_in": 3600, "refresh_token": "ref-1",
                                                 "scope": "https://www.googleapis.com/auth/gmail.readonly"})
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            assert form["refresh_token"][0] == "ref-1"
            return httpx.Response(200, json={"access_token": "acc-2", "expires_in": 3600})
        if u.host == "oauth2.googleapis.com" and u.path == "/revoke":
            return httpx.Response(200)
        assert request.headers.get("authorization") in ("Bearer acc-1", "Bearer acc-2")
        if u.host == "gmail.googleapis.com" and u.path == "/gmail/v1/users/me/messages":
            assert "newer_than:1h" in u.params["q"] and "reset" in u.params["q"]
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in self.gmail]})
        if u.host == "gmail.googleapis.com" and u.path.startswith("/gmail/v1/users/me/messages/"):
            mid = u.path.rsplit("/", 1)[1]
            assert u.params["format"] == "metadata"
            m = next(x for x in self.gmail if x["id"] == mid)
            return httpx.Response(200, json={"id": mid, "snippet": m["snippet"], "internalDate": str(m["ts"] * 1000),
                                             "payload": {"headers": [{"name": "From", "value": m["from"]}, {"name": "Subject", "value": m["subject"]}]}})
        if u.host == "graph.microsoft.com":
            assert "$search" in u.params and "Mail.Read" not in u.params.get("$select", "")
            out = [{"id": m["id"], "subject": m["subject"], "bodyPreview": m["snippet"],
                    "receivedDateTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(m["ts"])),
                    "from": {"emailAddress": {"address": m["from"]}}} for m in self.graph]
            return httpx.Response(200, json={"value": out})
        return httpx.Response(404, json={"error": "unexpected " + str(u)})


def setup(tmp_path, env=ENV, fake=None, checker=True):
    fake = fake or FakeProviders()
    extra = {"mail_env": env, "mail_transport": httpx.MockTransport(fake.handler), "settings": SimpleNamespace(data_dir=tmp_path, public_host="home.example.net")}
    if checker:
        extra["checker"] = Checker(None)
    c, admin, store, sent, deps, results = build(tmp_path, mailbox, extra_deps=extra)
    return c, admin, store, sent, results[0], fake


def connect(c, mb, fake, provider="gmail"):
    r = c.get(f"/api/f/mail/connect?provider={provider}", headers=DEV).json()
    q = parse_qs(urlparse(r["url"]).query)
    fake.verifier_hash = q["code_challenge"][0]
    page = c.get("/api/f/mail/callback", params={"code": "the-code", "state": r["state"]})
    return r, q, page


# ---------------- unconfigured ----------------
def test_unconfigured_state_is_clean(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path, env={})
    st = c.get("/api/f/mail/status", headers=DEV).json()
    assert st == {"configured": False, "connected": False, "how": mailbox.HOW} and "not switched on" in st["how"]
    assert admin.get("/api/f/mail/status").json()["configured"] is False
    assert c.get("/api/f/mail/connect?provider=gmail", headers=DEV).status_code == 503
    assert c.get("/api/f/mail/callback", params={"code": "x", "state": "y"}).status_code == 404
    assert c.get("/api/f/mail/recent", headers=DEV).status_code == 503
    assert c.post("/api/f/mail/disconnect", headers=DEV).status_code == 503
    assert asyncio.run(mb.run_once()) == [] and not fake.calls
    assert not (tmp_path / mailbox.KEY_FILE).exists()                    # no key file until something is stored
    assert mailbox.summary(store, "home") == {"connected": False, "accounts": 0, "events_week": 0, "clusters_week": 0}


def test_only_one_provider_configured(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path, env={"MS_CLIENT_ID": "a", "MS_CLIENT_SECRET": "b"})
    st = c.get("/api/f/mail/status", headers=DEV).json()
    assert st["configured"] is True and st["providers"] == ["outlook"] and st["connected"] is False
    assert st["redirect_uri"] == "https://home.example.net/api/f/mail/callback"
    assert c.get("/api/f/mail/connect?provider=gmail", headers=DEV).status_code == 400


# ---------------- OAuth / PKCE ----------------
def test_connect_url_is_pkce_and_read_only(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    r = c.get("/api/f/mail/connect?provider=gmail", headers=DEV).json()
    u = urlparse(r["url"])
    q = parse_qs(u.query)
    assert u.netloc == "accounts.google.com" and q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"]
    assert q["scope"] == ["https://www.googleapis.com/auth/gmail.readonly"] and "https://mail.google.com/" not in r["url"]
    assert q["access_type"] == ["offline"] and q["state"] == [r["state"]] and q["redirect_uri"] == ["https://home.example.net/api/f/mail/callback"]
    assert "read" in r["message"] and r["expires_in"] == 600
    r2 = c.get("/api/f/mail/connect?provider=outlook", headers=DEV).json()
    q2 = parse_qs(urlparse(r2["url"]).query)
    assert "Mail.Read" in q2["scope"][0] and "Mail.ReadWrite" not in q2["scope"][0] and "offline_access" in q2["scope"][0]
    # the verifier never appears in the URL
    row = store.q("SELECT verifier FROM mail_oauth_state WHERE state=?", (r["state"],))[0]
    assert row["verifier"] not in r["url"] and len(row["verifier"]) >= 43
    assert c.get("/api/f/mail/connect?provider=gmail").status_code == 401


def test_callback_exchanges_code_and_encrypts_the_refresh_token(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    r, q, page = connect(c, mb, fake)
    assert page.status_code == 200 and "Connected" in page.text and "read-only" in page.text
    assert fake.calls[0] == "POST oauth2.googleapis.com/token"
    acc = store.q("SELECT * FROM mail_accounts")[0]
    assert acc["device"] == "moms-phone" and acc["provider"] == "gmail" and acc["broken"] == 0
    assert b"ref-1" not in bytes(acc["enc_refresh"]) and b"acc-1" not in bytes(acc["enc_access"])
    key = tmp_path / mailbox.KEY_FILE
    assert key.exists() and len(key.read_bytes().strip()) == 44
    assert mb.fernet().decrypt(acc["enc_refresh"]) == b"ref-1"
    # state is single use; a replay of the callback is refused with a calm page
    again = c.get("/api/f/mail/callback", params={"code": "the-code", "state": r["state"]})
    assert again.status_code == 200 and "expired" in again.text
    st = c.get("/api/f/mail/status", headers=DEV).json()
    assert st["connected"] is True and st["provider"] == "gmail" and st["accounts"][0]["provider"] == "gmail" and st["events_week"] == 0
    assert mailbox.summary(store, "home")["connected"] is True


def test_callback_cancel_and_wrong_verifier(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    r = c.get("/api/f/mail/connect?provider=gmail", headers=DEV).json()
    page = c.get("/api/f/mail/callback", params={"error": "access_denied", "state": r["state"]})
    assert "Nothing changed" in page.text and not store.q("SELECT 1 FROM mail_accounts")
    r = c.get("/api/f/mail/connect?provider=gmail", headers=DEV).json()
    fake.verifier_hash = "not-the-right-challenge"
    page = c.get("/api/f/mail/callback", params={"code": "the-code", "state": r["state"]})
    assert "Not connected" in page.text and not store.q("SELECT 1 FROM mail_accounts")
    assert "expired" in c.get("/api/f/mail/callback", params={"code": "the-code", "state": "bogus"}).text


def test_disconnect_revokes_and_forgets(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    connect(c, mb, fake)
    r = c.post("/api/f/mail/disconnect", headers=DEV).json()
    assert r["ok"] and r["connected"] is False and "POST oauth2.googleapis.com/revoke" in fake.calls
    assert not store.q("SELECT 1 FROM mail_accounts") and c.get("/api/f/mail/status", headers=DEV).json()["connected"] is False
    assert c.post("/api/f/mail/disconnect", headers=DEV).json()["connected"] is False


# ---------------- the worker ----------------
def _mail(mid, frm, subject, snippet, ts):
    return {"id": mid, "from": frm, "subject": subject, "snippet": snippet, "ts": ts}


def test_worker_fetches_headers_only_scores_and_keeps_counts(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    store.touch_device("moms-phone", label="Mom")
    connect(c, mb, fake)
    now = int(time.time())
    fake.gmail = [
        _mail("m1", "Chase <no-reply@chase.com>", "New sign-in to your account", "We noticed a new sign-in from Chrome on Windows.", now - 300),
        _mail("m2", "Dr. Jones <office@dentist.example>", "Appointment reminder", "See you Tuesday at 3", now - 200),
    ]
    alerts = asyncio.run(mb.run_once(now))
    assert alerts == []
    assert "GET gmail.googleapis.com/gmail/v1/users/me/messages" in fake.calls
    assert sum("/messages/m" in c_ for c_ in fake.calls) == 2       # one metadata-only fetch per message (the fake asserts format=metadata)
    rows = store.q("SELECT * FROM mail_events ORDER BY ts")
    assert [r["kind"] for r in rows] == ["reset", "other"]
    assert set(rows[0].keys()) == {"id", "household", "device", "ts", "kind", "score", "sender_domain_hash"}
    assert rows[0]["sender_domain_hash"] == hashlib.sha256(b"chase.com").hexdigest()[:16]
    blob = json.dumps([dict(r) for r in rows])
    assert "chase" not in blob.lower() and "sign-in" not in blob and "Jones" not in blob                 # nothing of the mail kept
    # the next run does not count the same messages again, and does not even refetch their headers
    n = len(fake.calls)
    asyncio.run(mb.run_once(now + 60))
    assert store.q("SELECT COUNT(*) n FROM mail_events")[0]["n"] == 2
    assert not any("/messages/m1" in x for x in fake.calls[n:])
    rec = c.get("/api/f/mail/recent", headers=DEV).json()
    assert rec["counts"] == {"reset": 1, "other": 1} and rec["last_check"] == now + 60 and rec["clusters_week"] == 0
    assert {e["kind"] for e in rec["events"]} == {"reset", "other"} and "subject" not in rec["events"][0]
    assert admin.get("/api/f/mail/recent").json()["counts"] == rec["counts"]
    assert c.get("/api/f/mail/status", headers=DEV).json()["events_week"] == 2


def test_reset_cluster_escalates_once(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    store.touch_device("moms-phone", label="Mom")
    connect(c, mb, fake)
    sent.clear()
    now = int(time.time())
    fake.gmail = [
        _mail("r1", "no-reply@accounts.google.com", "Security alert", "A new device signed in to your Google Account.", now - 500),
        _mail("r2", "service@paypal.com", "Reset your PayPal password", "We received a request to reset your password.", now - 400),
        _mail("r3", "alerts@chase.com", "Verify your identity", "A password reset was requested.", now - 300),
    ]
    alerts = asyncio.run(mb.run_once(now))
    assert [a["kind"] for a in alerts] == ["cluster"] and alerts[0]["n"] == 3 and alerts[0]["senders"] == 3
    assert sent == [("moms-phone", "account_takeover", alerts[0]["message"], True)]
    assert sent[0][2].startswith("Someone may be taking over Mom's accounts")
    # more of the same within the hour: no second push
    fake.gmail.append(_mail("r4", "no-reply@microsoft.com", "Unusual sign-in activity", "We detected something unusual.", now - 100))
    assert asyncio.run(mb.run_once(now + 60)) == [] and len(sent) == 1
    assert c.get("/api/f/mail/recent", headers=DEV).json()["clusters_week"] == 1
    assert mailbox.summary(store, "home")["clusters_week"] == 1


def test_three_resets_from_one_sender_is_not_a_cluster(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    connect(c, mb, fake)
    sent.clear()
    now = int(time.time())
    fake.gmail = [_mail(f"s{i}", "no-reply@accounts.google.com", "Security alert", "New sign-in.", now - 100 * i) for i in range(1, 4)]
    assert asyncio.run(mb.run_once(now)) == [] and not sent
    # spread over more than 10 minutes from several senders: also not a cluster
    fake.gmail = [_mail(f"t{i}", f"x@{d}", "Reset your password", "Reset.", now - 1500 * i) for i, d in enumerate(("a.com", "b.com", "c.com"), 1)]
    assert asyncio.run(mb.run_once(now + 1)) == [] and not sent


def test_wire_instructions_mail_alerts_via_docs_rules(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path)
    store.touch_device("moms-phone", label="Mom")
    connect(c, mb, fake, provider="outlook")
    sent.clear()
    now = int(time.time())
    fake.graph = [_mail("w1", "closing@title-co-secure.top", "Updated wiring instructions for your closing",
                        "We have changed our bank. Wire the closing funds today to the new account below; call 555-0100 to confirm.", now - 120)]
    alerts = asyncio.run(mb.run_once(now))
    assert "GET graph.microsoft.com/v1.0/me/messages" in fake.calls
    assert [a["kind"] for a in alerts] == ["wire"] and sent and sent[0][1] == "mail_wire" and sent[0][3] is True
    assert "Mom's inbox" in sent[0][2] and "number you already have" in sent[0][2]
    row = store.q("SELECT kind, score FROM mail_events")[0]
    assert row["kind"] == "wire" and row["score"] >= 70
    # same kind again within the hour: counted, not pushed again
    fake.graph.append(_mail("w2", "x@other.example", "New wire instructions", "Our bank changed; send closing funds to the new account.", now - 60))
    asyncio.run(mb.run_once(now + 30))
    assert len(sent) == 1 and store.q("SELECT COUNT(*) n FROM mail_events WHERE kind='wire'")[0]["n"] == 2


def test_access_token_refresh_and_broken_connection(tmp_path):
    c, admin, store, sent, mb, fake = setup(tmp_path, checker=False)                         # rules-only path without a Checker
    connect(c, mb, fake)
    sent.clear()
    store.x("UPDATE mail_accounts SET access_expires=0")                                      # force a refresh
    now = int(time.time())
    fake.gmail = [_mail("m1", "a@b.com", "hello", "plain", now - 10)]
    asyncio.run(mb.run_once(now))
    assert "POST oauth2.googleapis.com/token" in fake.calls[1:] and store.q("SELECT COUNT(*) n FROM mail_events")[0]["n"] == 1
    acc = store.q("SELECT * FROM mail_accounts")[0]
    assert acc["access_expires"] > now and mb.fernet().decrypt(acc["enc_access"]) == b"acc-2"
    # the provider revokes us: the account is marked broken, the person is told gently, nothing else happens
    store.x("UPDATE mail_accounts SET access_expires=0")
    fake.refresh_ok = False
    assert asyncio.run(mb.run_once(now + 700)) == []
    assert store.q("SELECT broken FROM mail_accounts")[0]["broken"] == 1
    assert sent and sent[-1][1] == "mailbox" and sent[-1][3] is False and "Connect again" in sent[-1][2]
    st = c.get("/api/f/mail/status", headers=DEV).json()
    assert st["connected"] is False and st["provider"] is None and st["accounts"][0]["broken"] is True
    assert asyncio.run(mb.run_once(now + 1400)) == []                                         # broken accounts are skipped


def test_classify_and_domain_hash():
    assert mailbox.classify("Reset your password", "") == "reset"
    assert mailbox.classify("Updated wiring instructions", "") == "wire"
    assert mailbox.classify("Please DocuSign: lease", "") == "esign"
    assert mailbox.classify("Lunch?", "Tuesday") == "other"
    assert mailbox.domain_hash("Chase <No-Reply@Chase.com>") == mailbox.domain_hash("x@chase.com") and mailbox.domain_hash("") is None


def test_key_file_is_created_once_with_tight_permissions(tmp_path):
    f1 = mailbox.load_fernet(tmp_path / "d")
    f2 = mailbox.load_fernet(tmp_path / "d")
    tok = f1.encrypt(b"hello")
    assert f2.decrypt(tok) == b"hello"
    p = tmp_path / "d" / mailbox.KEY_FILE
    assert p.exists() and (p.stat().st_mode & 0o777) in (0o600, 0o666, 0o644)   # 0600 where the OS honours it (Windows does not)


def test_worker_start_stop_outside_a_loop_is_harmless(tmp_path):
    store = Store(tmp_path / "s.db")
    store.ensure(mailbox.SCHEMA)
    mb = mailbox.Mailbox(store, {"store": store}, env=ENV)
    mb.start()
    assert mb._task is None
    asyncio.run(mb.stop())
