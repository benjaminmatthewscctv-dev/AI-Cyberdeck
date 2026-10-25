"""Mailbox connector (Part 3: #5) — read-only, processed on the home PC, nothing of the mail kept.

The clearest sign that someone is taking over a person's accounts is a burst of "reset your
password" / "new sign-in" emails from different services within a few minutes. The second is a
letter in the inbox saying "we changed our bank — send the money here instead". This module lets a
person connect their Gmail or Outlook mailbox to Guardian with the smallest possible permission
(read-only: `gmail.readonly` / `Mail.Read`; never the full `https://mail.google.com/` scope), and
every 10 minutes looks ONLY at the headers and the one-line snippet of messages from the last hour
that match the reset / sign-in / wire / e-sign words. Each one is scored with the same rules as the
"Is this legit?" checker, and only this is kept:

    mail_events(device, ts, kind, score, sender_domain_hash)

No subject, no body, no sender address, no message id (a short hash is kept for two days so a
message is not counted twice). The refresh token is encrypted at rest with a key file that lives
only on the home PC (Fernet; `<DATA_DIR>/mail_token.key`, mode 0600).

Watchers (add_watcher): another module may ask for one more narrow, read-only look per check. "My exposure" (Part 7B)
does this only while a member has removal requests waiting: it asks for mail from those data brokers' own domains,
gets the headers + one-line preview in memory, and keeps only "broker id + time" when one asks to confirm an opt-out.

The "watch" link kind (Part 8B, Email Trail): ONE extra Gmail account per household, the Workspace watch mailbox
(TRAIL_MAILBOX) that the alias domain's catch-all delivers to. It is linked by the admin from trail.py
(`connect(..., link_kind="watch")`, stored as provider "gmail_watch", device "trail-watch:<household>") with scope
`gmail.modify` so Guardian can put its own labels (Guardian/Evidence, ...) on messages. The code never trashes,
deletes, sends or drafts anything: `GmailAPI` below is the only way trail.py talks to Gmail and it refuses those
endpoints. The watch mailbox is not part of the account-takeover check. Credentials: TRAIL_GMAIL_CLIENT_ID /
TRAIL_GMAIL_CLIENT_SECRET (the Workspace's Internal OAuth client), else the GMAIL_CLIENT_* pair.

Configuration: env GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET and/or MS_CLIENT_ID / MS_CLIENT_SECRET.
Unconfigured: GET /api/f/mail/status says {configured: false, how: "..."} and every other mail route
answers 503 with the same explanation. The OAuth redirect URI must be registered with the provider:
MAIL_REDIRECT_URI, else https://<PUBLIC_HOST>/api/f/mail/callback (status shows it).

Routes:
    GET  /api/f/mail/status                     device or admin
    GET  /api/f/mail/connect?provider=gmail|outlook   device -> {url, state, provider, expires_in}
    GET  /api/f/mail/callback?code&state        the browser lands here after consent (state proves the request)
    GET  /api/f/mail/recent                     device or admin -> counts and kinds only
    POST /api/f/mail/disconnect                 device
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import html
import logging
import os
import re
import secrets
import time
from pathlib import Path

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from .checker import score_text
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.mailbox")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_accounts (
    device TEXT PRIMARY KEY, household TEXT NOT NULL, provider TEXT NOT NULL, enc_refresh BLOB NOT NULL,
    enc_access BLOB, access_expires INTEGER NOT NULL DEFAULT 0, connected_ts INTEGER NOT NULL,
    last_check INTEGER NOT NULL DEFAULT 0, broken INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mail_oauth_state (
    state TEXT PRIMARY KEY, device TEXT NOT NULL, household TEXT NOT NULL, provider TEXT NOT NULL,
    verifier TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS mail_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT NOT NULL, ts INTEGER NOT NULL,
    kind TEXT NOT NULL, score INTEGER NOT NULL, sender_domain_hash TEXT);
CREATE TABLE IF NOT EXISTS mail_seen (
    device TEXT NOT NULL, msg_hash TEXT NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY (device, msg_hash));
CREATE TABLE IF NOT EXISTS mail_clusters (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT NOT NULL, ts INTEGER NOT NULL,
    n INTEGER NOT NULL, senders INTEGER NOT NULL);
"""

INTERVAL_S = 10 * 60
LOOKBACK_S = 3600
STATE_TTL_S = 10 * 60
SEEN_KEEP_S = 2 * 86400
CLUSTER_WINDOW_S = 10 * 60
CLUSTER_MIN_MAILS = 3
CLUSTER_MIN_SENDERS = 2
CLUSTER_QUIET_S = 3600
WIRE_ALERT_AT = 70
KEY_FILE = "mail_token.key"

HOW = ("Mailbox watching is not switched on for this Guardian yet. It needs a Google and/or Microsoft app registration "
       "on the home PC (GMAIL_CLIENT_ID/GMAIL_CLIENT_SECRET, MS_CLIENT_ID/MS_CLIENT_SECRET). Until then, forward any "
       "odd 'reset your password' email to a family member, or paste it into Check.")

SEARCH_TERMS = ['reset', 'verify', '"new sign-in"', '"security alert"', '"wiring instructions"', 'servicer', 'DocuSign', '"e-sign"']
GMAIL_QUERY = "newer_than:1h (" + " OR ".join(SEARCH_TERMS) + ")"
GRAPH_SEARCH = " OR ".join(SEARCH_TERMS)

PROVIDERS = {
    "gmail": {
        "label": "Gmail", "env_id": "GMAIL_CLIENT_ID", "env_secret": "GMAIL_CLIENT_SECRET",
        "auth": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
        "revoke": "https://oauth2.googleapis.com/revoke", "scope": "https://www.googleapis.com/auth/gmail.readonly",
        "extra": {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "false"},
        "list": "https://gmail.googleapis.com/gmail/v1/users/me/messages",
    },
    "outlook": {
        "label": "Outlook", "env_id": "MS_CLIENT_ID", "env_secret": "MS_CLIENT_SECRET",
        "auth": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token", "revoke": None,
        "scope": "offline_access https://graph.microsoft.com/Mail.Read", "extra": {"response_mode": "query"},
        "list": "https://graph.microsoft.com/v1.0/me/messages",
    },
}
FORBIDDEN_SCOPES = ("https://mail.google.com/", "gmail.modify", "gmail.compose", "Mail.ReadWrite", "Mail.Send")
# The watch mailbox (Email Trail): labels only. gmail.modify is the narrowest scope that can add a label to a message;
# full access, compose, send, insert and settings are never asked for or kept.
WATCH = "gmail_watch"
WATCH_DEVICE = "trail-watch:{household}"
WATCH_PROVIDER = {
    **PROVIDERS["gmail"], "label": "Gmail (watch mailbox)", "env_id": "TRAIL_GMAIL_CLIENT_ID",
    "env_secret": "TRAIL_GMAIL_CLIENT_SECRET", "fallback_id": "GMAIL_CLIENT_ID", "fallback_secret": "GMAIL_CLIENT_SECRET",
    "scope": "https://www.googleapis.com/auth/gmail.modify",
}
WATCH_FORBIDDEN_SCOPES = ("https://mail.google.com/", "gmail.compose", "gmail.send", "gmail.insert", "gmail.settings",
                          "Mail.ReadWrite", "Mail.Send")
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
# Paths GmailAPI refuses to call, whatever the caller asks for (tested: no such request is ever made).
GMAIL_REFUSED = re.compile(r"/(trash|untrash|delete|batchDelete|batchModify|send|import|insert|drafts|settings)(/|$)", re.I)

KIND_RES = [
    ("wire", re.compile(r"wir(e|ing) instructions|new wire|wire transfer|servicer|closing funds|title company|changed (our|the) bank|updated (bank|payment) (details|instructions)", re.I)),
    ("esign", re.compile(r"docusign|e-?sign|sign (the|this|your) document|signature request", re.I)),
    ("reset", re.compile(r"reset|new sign[- ]?in|signed in|security alert|verify|verification|unusual (activity|sign)|password|one[- ]time (code|passcode)|login code", re.I)),
]
KIND_TEXT = {"reset": "password reset / new sign-in", "wire": "where to send money", "esign": "e-signature request", "other": "other"}


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _msg_hash(device: str, mid: str) -> str:
    return hashlib.sha256(f"{device}:{mid}".encode()).hexdigest()[:24]


def domain_hash(sender: str | None) -> str | None:
    if not sender:
        return None
    m = re.search(r"@([A-Za-z0-9.-]+)", sender)
    dom = (m.group(1) if m else sender).strip().lower().rstrip(">").strip()
    return hashlib.sha256(dom.encode()).hexdigest()[:16] if dom else None


def classify(subject: str, snippet: str) -> str:
    text = f"{subject}\n{snippet}"
    for kind, rx in KIND_RES:
        if rx.search(text):
            return kind
    return "other"


def _data_dir(deps: dict) -> Path:
    s = deps.get("settings")
    d = getattr(s, "data_dir", None) if s is not None else None
    return Path(str(d)) if d else Path(os.environ.get("DATA_DIR") or "data")


def load_fernet(data_dir: Path, key_file: str = KEY_FILE):
    """The at-rest key for refresh tokens (and, with its own key_file, other modules' secrets such as the exposure
    check's identifiers): created once, 0600, never leaves the home PC."""
    from cryptography.fernet import Fernet
    data_dir.mkdir(parents=True, exist_ok=True)
    p = data_dir / key_file
    if not p.exists():
        p.write_bytes(Fernet.generate_key())
        with contextlib.suppress(OSError):
            p.chmod(0o600)
    return Fernet(p.read_bytes().strip())


def _whose(store, device: str) -> str:
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    label = (r[0]["label"] or "").strip() if r else ""
    return f"{label}'s" if label else "a family member's"


class GmailAPI:
    """The only Gmail calls the Email Trail makes, on one connected account: list message ids, read one message in full
    (in memory), read one attachment's bytes (to hash them — never opened), read the account's own address, list and
    create labels, and add labels to a message. Adding labels needs the watch link (`can_label`); a read-only account
    can never be changed. Trash, delete, send, drafts, import, insert, settings and the batch calls are refused here,
    whatever the caller asks."""

    def __init__(self, client: httpx.AsyncClient, token: str, can_label: bool = False):
        self.c, self.can_label = client, can_label
        self.h = {"authorization": f"Bearer {token}"}
        self.calls = 0

    def _url(self, path: str) -> str:
        url = f"{GMAIL_API}/{path.lstrip('/')}"
        if GMAIL_REFUSED.search(httpx.URL(url).path):
            raise PermissionError("Guardian never trashes, deletes, sends or drafts mail")
        return url

    async def _get(self, path: str, params=None) -> httpx.Response:
        self.calls += 1
        return await self.c.get(self._url(path), params=params, headers=self.h)

    async def _post(self, path: str, body: dict) -> httpx.Response:
        if not self.can_label:
            raise PermissionError("this mailbox is linked read-only")
        self.calls += 1
        return await self.c.post(self._url(path), json=body, headers=self.h)

    async def address(self) -> str | None:
        r = await self._get("profile")
        a = r.json().get("emailAddress") if r.status_code == 200 else None
        return str(a).strip().lower() if a and "@" in str(a) else None

    async def list_ids(self, query: str, limit: int = 50) -> list[str]:
        r = await self._get("messages", {"q": query, "maxResults": min(100, max(1, limit))})
        r.raise_for_status()
        return [str(m["id"]) for m in (r.json().get("messages") or [])[:limit] if m.get("id")]

    async def message(self, mid: str) -> dict | None:
        r = await self._get(f"messages/{mid}", {"format": "full"})
        return r.json() if r.status_code == 200 else None

    async def attachment(self, mid: str, aid: str) -> bytes | None:
        r = await self._get(f"messages/{mid}/attachments/{aid}")
        if r.status_code != 200:
            return None
        data = str(r.json().get("data") or "")
        try:
            return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        except (ValueError, TypeError):
            return None

    async def label_ids(self, names: list[str]) -> dict[str, str]:
        """name -> id for Guardian's own labels, creating the missing ones (watch link only)."""
        r = await self._get("labels")
        r.raise_for_status()
        have = {str(x.get("name")): str(x.get("id")) for x in (r.json().get("labels") or [])}
        out = {}
        for n in names:
            if n in have:
                out[n] = have[n]
            elif self.can_label:
                c = await self._post("labels", {"name": n, "labelListVisibility": "labelShow", "messageListVisibility": "show"})
                if c.status_code in (200, 201):
                    out[n] = str(c.json().get("id"))
        return out

    async def add_labels(self, mid: str, label_ids: list[str]) -> bool:
        if not label_ids:
            return False
        r = await self._post(f"messages/{mid}/modify", {"addLabelIds": list(label_ids)})   # never removeLabelIds
        return r.status_code == 200


class Mailbox:
    """All the logic; `mount` wires it to routes and api.py starts/stops it as a worker."""

    def __init__(self, store, deps: dict, env: dict | None = None, transport=None, redirect_uri: str | None = None):
        self.store, self.deps = store, deps
        self.env = env if env is not None else dict(os.environ)
        self.transport = transport                 # tests: httpx.MockTransport; None = real network
        self.checker = deps.get("checker")
        self.notify = deps.get("notify")
        self._task: asyncio.Task | None = None
        self._fernet = None
        self.watchers: list = []                  # other modules' narrow looks at the same mailbox (add_watcher)
        self.providers = {name: p for name, p in PROVIDERS.items() if self.env.get(p["env_id"]) and self.env.get(p["env_secret"])}
        self.watch = WATCH_PROVIDER if all(self._creds(WATCH_PROVIDER)) else None   # Email Trail watch mailbox
        self.redirect_uri = redirect_uri or self._redirect_uri()

    def _creds(self, p: dict) -> tuple[str, str]:
        """(client id, client secret) for a provider entry; the watch link falls back to the family Gmail client."""
        cid, sec = self.env.get(p["env_id"]) or "", self.env.get(p["env_secret"]) or ""
        if not (cid and sec) and p.get("fallback_id"):
            cid, sec = self.env.get(p["fallback_id"]) or "", self.env.get(p["fallback_secret"]) or ""
        return cid, sec

    def _provider(self, name: str) -> dict | None:
        return self.watch if name == WATCH else self.providers.get(name)

    # ---------------- configuration ----------------
    @property
    def configured(self) -> bool:
        return bool(self.providers)

    def _redirect_uri(self) -> str:
        if self.env.get("MAIL_REDIRECT_URI"):
            return self.env["MAIL_REDIRECT_URI"].strip()
        s = self.deps.get("settings")
        host = getattr(s, "public_host", "") if s is not None else ""
        return f"https://{host}/api/f/mail/callback" if host else "http://127.0.0.1/api/f/mail/callback"

    def fernet(self):
        if self._fernet is None:
            self._fernet = load_fernet(_data_dir(self.deps))
        return self._fernet

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=15, transport=self.transport, headers={"user-agent": "Guardian-Security-Center"})

    # ---------------- OAuth (PKCE) ----------------
    def connect(self, device: str, household: str, provider: str, link_kind: str = "read") -> dict:
        if link_kind == "watch":
            if not self.watch:
                raise HTTPException(503, HOW)
            provider, p = WATCH, self.watch
            assert not any(f in p["scope"] for f in WATCH_FORBIDDEN_SCOPES), "the watch mailbox gets labels only"
        else:
            if not self.configured:
                raise HTTPException(503, HOW)
            p = self.providers.get(provider)
            if not p:
                raise HTTPException(400, "provider must be " + " or ".join(self.providers) if self.providers else "No mail provider is set up")
            assert not any(f in p["scope"] for f in FORBIDDEN_SCOPES), "only read-only mail scopes are allowed"
        now = int(time.time())
        self.store.x("DELETE FROM mail_oauth_state WHERE ts<?", (now - STATE_TTL_S,))
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(64)
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        self.store.x("INSERT INTO mail_oauth_state(state,device,household,provider,verifier,ts) VALUES(?,?,?,?,?,?)",
                     (state, device, household, provider, verifier, now))
        params = {"client_id": self._creds(p)[0], "redirect_uri": self.redirect_uri, "response_type": "code",
                  "scope": p["scope"], "state": state, "code_challenge": challenge, "code_challenge_method": "S256", **p["extra"]}
        url = str(httpx.URL(p["auth"], params=params))
        msg = (f"Guardian will only be able to read {p['label']} and add its own labels — never send, delete or move anything."
               if provider == WATCH else
               f"Guardian will only be able to read {p['label']} — never send, delete or change anything.")
        return {"url": url, "state": state, "provider": provider, "expires_in": STATE_TTL_S, "message": msg}

    async def callback(self, code: str | None, state: str | None, error: str | None = None) -> dict:
        if not self.configured and not self.watch:
            raise HTTPException(404, "Not found")
        now = int(time.time())
        rows = self.store.q("SELECT * FROM mail_oauth_state WHERE state=?", (state or "",))
        if not rows or rows[0]["ts"] < now - STATE_TTL_S:
            raise HTTPException(400, "This connection link has expired. Open Guardian and try Connect again.")
        row = rows[0]
        self.store.x("DELETE FROM mail_oauth_state WHERE state=?", (state,))
        if error or not code:
            return {"ok": False, "cancelled": True, "provider": row["provider"]}
        p = self._provider(row["provider"])
        if not p:
            raise HTTPException(503, HOW)
        cid, csec = self._creds(p)
        data = {"client_id": cid, "client_secret": csec, "code": code,
                "code_verifier": row["verifier"], "grant_type": "authorization_code", "redirect_uri": self.redirect_uri}
        async with self._client() as c:
            r = await c.post(p["token"], data=data)
        if r.status_code != 200:
            log.warning("mail token exchange failed: %s", r.status_code)
            raise HTTPException(502, "The mail provider did not accept the connection. Please try again in a minute.")
        tok = r.json()
        refresh = tok.get("refresh_token")
        if not refresh:
            raise HTTPException(502, "The mail provider did not give Guardian a lasting connection. Remove Guardian from the "
                                     "account's connected apps and try again.")
        granted = str(tok.get("scope", ""))
        if any(f in granted for f in (WATCH_FORBIDDEN_SCOPES if row["provider"] == WATCH else FORBIDDEN_SCOPES)):
            raise HTTPException(502, "More access was granted than Guardian asked for; the connection was not kept.")
        f = self.fernet()
        access = tok.get("access_token")
        expires = now + int(tok.get("expires_in", 0) or 0) - 60
        self.store.x("""INSERT INTO mail_accounts(device,household,provider,enc_refresh,enc_access,access_expires,connected_ts,last_check,broken)
                        VALUES(?,?,?,?,?,?,?,0,0) ON CONFLICT(device) DO UPDATE SET household=excluded.household,
                        provider=excluded.provider, enc_refresh=excluded.enc_refresh, enc_access=excluded.enc_access,
                        access_expires=excluded.access_expires, connected_ts=excluded.connected_ts, broken=0""",
                     (row["device"], row["household"], row["provider"], f.encrypt(refresh.encode()),
                      f.encrypt(access.encode()) if access else None, expires, now))
        return {"ok": True, "provider": row["provider"], "device": row["device"]}

    async def disconnect(self, device: str) -> dict:
        if not self.configured and not self.watch:
            raise HTTPException(503, HOW)
        rows = self.store.q("SELECT provider, enc_refresh FROM mail_accounts WHERE device=?", (device,))
        if not rows:
            return {"ok": True, "connected": False, "message": "No mailbox was connected."}
        p = self._provider(rows[0]["provider"]) or PROVIDERS.get(rows[0]["provider"]) or (
            WATCH_PROVIDER if rows[0]["provider"] == WATCH else None)
        if p and p.get("revoke"):
            with contextlib.suppress(Exception):
                token = self.fernet().decrypt(rows[0]["enc_refresh"]).decode()
                async with self._client() as c:
                    await c.post(p["revoke"], data={"token": token})
        self.store.x("DELETE FROM mail_accounts WHERE device=?", (device,))
        self.store.x("DELETE FROM mail_seen WHERE device=?", (device,))
        return {"ok": True, "connected": False, "message": "Guardian no longer has access to the mailbox. Past counts are kept for a week."}

    # ---------------- the connected address (for "My exposure" email verification) ----------------
    async def account_address(self, device: str) -> str | None:
        """The email address of this phone's connected mailbox, read from the provider's own profile endpoint with the
        read-only token (Gmail users/me/profile is covered by gmail.readonly; Graph /me needs User.Read, which the
        Outlook scope does not ask for — a refusal simply means "not known"). Used only to compare with an address
        the member typed; it is never stored. None when no healthy mailbox is connected or the provider says no."""
        if not self.configured and not self.watch:
            return None
        rows = self.store.q("SELECT * FROM mail_accounts WHERE device=? AND broken=0", (device,))
        if not rows:
            return None
        acc = dict(rows[0])
        try:
            async with self._client() as c:
                token = await self._access_token(c, acc, int(time.time()))
                if not token:
                    return None
                headers = {"authorization": f"Bearer {token}"}
                if acc["provider"] in ("gmail", WATCH):
                    r = await c.get("https://gmail.googleapis.com/gmail/v1/users/me/profile", headers=headers)
                    addr = r.json().get("emailAddress") if r.status_code == 200 else None
                else:
                    r = await c.get("https://graph.microsoft.com/v1.0/me", params={"$select": "mail,userPrincipalName"}, headers=headers)
                    j = r.json() if r.status_code == 200 else {}
                    addr = j.get("mail") or j.get("userPrincipalName")
        except (httpx.HTTPError, ValueError):
            return None
        return str(addr).strip().lower() if addr and "@" in str(addr) else None

    # ---------------- status ----------------
    def status(self, household: str, device: str | None) -> dict:
        if not self.configured:
            return {"configured": False, "connected": False, "how": HOW}
        now = int(time.time())
        where, args = ("device=?", (device,)) if device else ("household=?", (household,))
        accounts = [{"provider": r["provider"], "since": r["connected_ts"], "last_check": r["last_check"] or None,
                     "broken": bool(r["broken"]), "kind": "watch" if r["provider"] == WATCH else "read"}
                    for r in self.store.q(f"SELECT * FROM mail_accounts WHERE {where}", args)]
        week = self._week(household, device, now)
        live = [a for a in accounts if not a["broken"] and a["kind"] == "read"]
        return {"configured": True, "providers": sorted(self.providers), "redirect_uri": self.redirect_uri,
                "connected": bool(live), "provider": live[0]["provider"] if live else None, "accounts": accounts, **week,
                "what_is_read": "Only the sender's domain, the subject line and the one-line preview of emails about resets, "
                                "sign-ins, wire instructions and e-signatures from the last hour. Nothing is stored except a "
                                "count, a kind and a score. If you chose \"Forward to me\" for Email Trail, mail sent to your "
                                "Guardian aliases is also read in full on the home PC (never stored) to see who sent it."}

    def _week(self, household: str, device: str | None, now: int) -> dict:
        since = now - 7 * 86400
        where, args = ("device=?", (device,)) if device else ("household=?", (household,))
        ev = self.store.q(f"SELECT COUNT(*) n FROM mail_events WHERE {where} AND ts>=?", (*args, since))[0]["n"]
        cl = self.store.q(f"SELECT COUNT(*) n FROM mail_clusters WHERE {where} AND ts>=?", (*args, since))[0]["n"]
        return {"events_week": int(ev), "clusters_week": int(cl)}

    def recent(self, household: str, device: str | None) -> dict:
        if not self.configured:
            raise HTTPException(503, HOW)
        now = int(time.time())
        since = now - 7 * 86400
        where, args = ("device=?", (device,)) if device else ("household=?", (household,))
        counts = {r["kind"]: int(r["n"]) for r in self.store.q(
            f"SELECT kind, COUNT(*) n FROM mail_events WHERE {where} AND ts>=? GROUP BY kind", (*args, since))}
        events = [{"ts": r["ts"], "kind": r["kind"], "kind_text": KIND_TEXT.get(r["kind"], r["kind"]), "score": r["score"]}
                  for r in self.store.q(f"SELECT ts, kind, score FROM mail_events WHERE {where} AND ts>=? ORDER BY ts DESC LIMIT 50", (*args, since))]
        last = self.store.q(f"SELECT MAX(last_check) t FROM mail_accounts WHERE {where}", args)[0]["t"]
        return {"days": 7, "counts": counts, "events": events, "last_check": last or None, **self._week(household, device, now)}

    # ---------------- the 10-minute worker ----------------
    def start(self):
        if not self.configured or self._task is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:                       # started outside an event loop (tests): nothing to schedule on
            return
        self._task = loop.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self):
        while True:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001
                log.exception("mailbox run failed")
            await asyncio.sleep(INTERVAL_S)

    async def run_once(self, now: int | None = None) -> list[dict]:
        """Check every connected mailbox once. Returns the alerts raised (for tests and the admin panel)."""
        if not self.configured:
            return []
        now = now or int(time.time())
        alerts: list[dict] = []
        self.store.x("DELETE FROM mail_seen WHERE ts<?", (now - SEEN_KEEP_S,))
        for acc in self.store.q("SELECT * FROM mail_accounts WHERE broken=0 AND provider!=?", (WATCH,)):   # trail.py scans the watch mailbox
            try:
                alerts += await self._check_account(dict(acc), now)
            except httpx.HTTPError:
                log.warning("mailbox fetch failed for %s", acc["provider"])
            except Exception:  # noqa: BLE001
                log.exception("mailbox check failed")
        return alerts

    async def _access_token(self, c: httpx.AsyncClient, acc: dict, now: int) -> str | None:
        f = self.fernet()
        if acc["enc_access"] and acc["access_expires"] > now:
            return f.decrypt(acc["enc_access"]).decode()
        p = self._provider(acc["provider"])
        if not p:
            return None
        cid, csec = self._creds(p)
        data = {"client_id": cid, "client_secret": csec, "grant_type": "refresh_token",
                "refresh_token": f.decrypt(acc["enc_refresh"]).decode()}
        if acc["provider"] == "outlook":
            data["scope"] = p["scope"]
        r = await c.post(p["token"], data=data)
        if r.status_code in (400, 401):
            self.store.x("UPDATE mail_accounts SET broken=1 WHERE device=?", (acc["device"],))
            if self.notify:
                await call(self.notify, acc["device"], "mailbox", (
                    "Guardian lost its connection to the Email Trail watch mailbox. Link it again in Security Center when "
                    "convenient." if acc["provider"] == WATCH else
                    "Guardian lost its read-only connection to the mailbox. "
                    "Open Guardian → Protect → Accounts and tap Connect again when convenient."), escalate=False)
            return None
        r.raise_for_status()
        tok = r.json()
        access = tok["access_token"]
        expires = now + int(tok.get("expires_in", 3600)) - 60
        self.store.x("UPDATE mail_accounts SET enc_access=?, access_expires=? WHERE device=?", (f.encrypt(access.encode()), expires, acc["device"]))
        return access

    # ---------------- full-message access for the Email Trail ----------------
    def gmail_account(self, device: str) -> dict | None:
        """The healthy Gmail link (family read-only or the watch mailbox) for this device id, or None."""
        rows = self.store.q("SELECT * FROM mail_accounts WHERE device=? AND broken=0 AND provider IN ('gmail', ?)", (device, WATCH))
        return dict(rows[0]) if rows and self._provider(rows[0]["provider"]) else None

    @contextlib.asynccontextmanager
    async def gmail_session(self, device: str):
        """`async with mb.gmail_session(device) as g:` -> a GmailAPI (labels allowed only on the watch link) or None."""
        acc = self.gmail_account(device)
        if not acc:
            yield None
            return
        async with self._client() as c:
            token = await self._access_token(c, acc, int(time.time()))
            yield GmailAPI(c, token, can_label=acc["provider"] == WATCH) if token else None
        self.store.x("UPDATE mail_accounts SET last_check=? WHERE device=?", (int(time.time()), device))

    # ---------------- watchers ----------------
    def add_watcher(self, w) -> None:
        """Another module's narrow, read-only look at the same mailbox (e.g. "My exposure" catching opt-out confirmation
        emails). `w` has: name; wants(device) -> bool; gmail_query(device) -> str; graph_search(device) -> str;
        async handle(device, provider, msgs, now). Messages ({id, from, subject, snippet, ts}) are handed over in memory
        and never stored here; only a short seen-hash is kept (two days) so one message is handed over once."""
        if w not in self.watchers:
            self.watchers.append(w)

    async def _watch(self, c: httpx.AsyncClient, headers: dict, acc: dict, now: int) -> None:
        device = acc["device"]
        for w in self.watchers:
            try:
                if not await call(w.wants, device):
                    continue
                seen = lambda mid, name=w.name: _msg_hash(device, f"{name}:{mid}")   # noqa: E731
                if acc["provider"] == "gmail":
                    msgs = await self._gmail(c, headers, now, device, query=w.gmail_query(device), seen=seen)
                else:
                    msgs = await self._graph(c, headers, now, search=w.graph_search(device), lookback=86400)
                fresh = []
                for m in msgs:
                    mh = seen(str(m.get("id", "")))
                    if self.store.q("SELECT 1 FROM mail_seen WHERE device=? AND msg_hash=?", (device, mh)):
                        continue
                    self.store.x("INSERT INTO mail_seen(device,msg_hash,ts) VALUES(?,?,?)", (device, mh, now))
                    fresh.append(m)
                if fresh:
                    await call(w.handle, device, acc["provider"], fresh, now)
            except httpx.HTTPError:
                log.warning("mailbox watcher %s fetch failed", getattr(w, "name", "?"))
            except Exception:  # noqa: BLE001 - one watcher must never stop the account check
                log.exception("mailbox watcher failed")

    async def _check_account(self, acc: dict, now: int) -> list[dict]:
        async with self._client() as c:
            token = await self._access_token(c, acc, now)
            if not token:
                return []
            headers = {"authorization": f"Bearer {token}"}
            msgs = await (self._gmail(c, headers, now, acc["device"]) if acc["provider"] == "gmail" else self._graph(c, headers, now))
            if self.watchers:
                await self._watch(c, headers, acc, now)
        self.store.x("UPDATE mail_accounts SET last_check=? WHERE device=?", (now, acc["device"]))
        alerts: list[dict] = []
        for m in msgs:
            ev = await self.ingest(acc["household"], acc["device"], m, now)
            if ev and ev.get("alert"):
                alerts.append(ev["alert"])
        cl = await self.check_cluster(acc["household"], acc["device"], now)
        if cl:
            alerts.append(cl)
        return alerts

    async def _gmail(self, c, headers, now, device: str, query: str = GMAIL_QUERY, seen=None) -> list[dict]:
        seen = seen or (lambda mid: _msg_hash(device, mid))
        r = await c.get(PROVIDERS["gmail"]["list"], params={"q": query, "maxResults": 50}, headers=headers)
        r.raise_for_status()
        out = []
        for ref in (r.json().get("messages") or [])[:50]:
            mid = ref.get("id")
            if not mid or self.store.q("SELECT 1 FROM mail_seen WHERE device=? AND msg_hash=?", (device, seen(mid))):
                continue                                   # already counted: do not even fetch its headers again
            d = await c.get(f"{PROVIDERS['gmail']['list']}/{mid}",
                            params=[("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject")], headers=headers)
            if d.status_code != 200:
                continue
            j = d.json()
            hs = {h.get("name", "").lower(): h.get("value", "") for h in (j.get("payload") or {}).get("headers") or []}
            ts = int(int(j.get("internalDate", now * 1000)) / 1000)
            out.append({"id": mid, "from": hs.get("from", ""), "subject": hs.get("subject", ""), "snippet": j.get("snippet", ""), "ts": ts})
        return out

    async def _graph(self, c, headers, now, search: str = GRAPH_SEARCH, lookback: int = LOOKBACK_S) -> list[dict]:
        since = dt.datetime.fromtimestamp(now - lookback, dt.timezone.utc)
        r = await c.get(PROVIDERS["outlook"]["list"], headers={**headers, "ConsistencyLevel": "eventual"},
                        params={"$search": f'"{search}"', "$top": 50, "$select": "id,from,subject,bodyPreview,receivedDateTime"})
        r.raise_for_status()
        out = []
        for m in (r.json().get("value") or [])[:50]:
            rec = m.get("receivedDateTime") or ""
            try:
                when = dt.datetime.fromisoformat(rec.replace("Z", "+00:00"))
            except ValueError:
                when = dt.datetime.fromtimestamp(now, dt.timezone.utc)
            if when < since:
                continue
            frm = ((m.get("from") or {}).get("emailAddress") or {}).get("address", "")
            out.append({"id": m.get("id", ""), "from": frm, "subject": m.get("subject", ""), "snippet": (m.get("bodyPreview") or "")[:300],
                        "ts": int(when.timestamp())})
        return out

    async def ingest(self, household: str, device: str, m: dict, now: int) -> dict | None:
        """Score one message's headers+snippet, keep only the event row. Returns {kind, score, alert?} or None if seen."""
        mh = _msg_hash(device, str(m.get("id", "")))
        if self.store.q("SELECT 1 FROM mail_seen WHERE device=? AND msg_hash=?", (device, mh)):
            return None
        self.store.x("INSERT INTO mail_seen(device,msg_hash,ts) VALUES(?,?,?)", (device, mh, now))
        subject, snippet, sender = str(m.get("subject") or "")[:300], str(m.get("snippet") or "")[:500], str(m.get("from") or "")
        text = f"{subject}\n{snippet}"
        kind = classify(subject, snippet)
        if self.checker is not None and hasattr(self.checker, "check_message"):
            v = await call(self.checker.check_message, text, sender, [])
        else:
            v = score_text(text, sender)
        score = int(v.get("score", 0))
        if kind == "wire":
            try:
                from . import docs
                dv = docs.score(text, kind="servicer_change")
                score = max(score, int(dv.get("score", 0)))
            except Exception:  # noqa: BLE001
                log.exception("docs.score failed")
        ts = int(m.get("ts") or now)
        self.store.x("INSERT INTO mail_events(household,device,ts,kind,score,sender_domain_hash) VALUES(?,?,?,?,?,?)",
                     (household, device, ts, kind, score, domain_hash(sender)))
        out: dict = {"kind": kind, "score": score}
        if kind == "wire" and score >= WIRE_ALERT_AT:
            prior = self.store.q("SELECT COUNT(*) n FROM mail_events WHERE device=? AND kind='wire' AND score>=? AND ts>=?",
                                 (device, WIRE_ALERT_AT, now - CLUSTER_QUIET_S))[0]["n"]
            if prior <= 1:
                msg = (f"An email arrived in {_whose(self.store, device)} inbox asking to change where money is sent (new wiring or "
                       f"bank instructions). That is the classic set-up for a fake-servicer scam. Call the company on the number "
                       f"you already have — not one from the email — before sending anything.")
                if self.notify:
                    await call(self.notify, device, "mail_wire", msg, escalate=True)
                out["alert"] = {"kind": "wire", "device": device, "message": msg}
        return out

    async def check_cluster(self, household: str, device: str, now: int) -> dict | None:
        """>= 3 reset / new-sign-in mails from >= 2 different senders inside any 10-minute window of the last hour."""
        rows = self.store.q("SELECT ts, sender_domain_hash FROM mail_events WHERE device=? AND kind='reset' AND ts>=? ORDER BY ts",
                            (device, now - LOOKBACK_S - CLUSTER_WINDOW_S))
        best = None
        for i, r in enumerate(rows):
            window = [x for x in rows[i:] if x["ts"] - r["ts"] <= CLUSTER_WINDOW_S]
            senders = {x["sender_domain_hash"] for x in window if x["sender_domain_hash"]}
            if len(window) >= CLUSTER_MIN_MAILS and len(senders) >= CLUSTER_MIN_SENDERS:
                if not best or len(window) > best[0]:
                    best = (len(window), len(senders))
        if not best:
            return None
        if self.store.q("SELECT 1 FROM mail_clusters WHERE device=? AND ts>=?", (device, now - CLUSTER_QUIET_S)):
            return None
        self.store.x("INSERT INTO mail_clusters(household,device,ts,n,senders) VALUES(?,?,?,?,?)", (household, device, now, best[0], best[1]))
        msg = (f"Someone may be taking over {_whose(self.store, device)} accounts: {best[0]} password-reset or new sign-in emails "
               f"arrived within a few minutes from {best[1]} different services. Call them now, and tell them not to approve "
               f"anything or type in any codes until you have talked.")
        if self.notify:
            await call(self.notify, device, "account_takeover", msg, escalate=True)
        return {"kind": "cluster", "device": device, "n": best[0], "senders": best[1], "message": msg}


def summary(store, household: str) -> dict:
    now = int(time.time())
    since = now - 7 * 86400
    acc = store.q("SELECT COUNT(*) n FROM mail_accounts WHERE household=? AND broken=0 AND provider!=?", (household, WATCH))[0]["n"]
    ev = store.q("SELECT COUNT(*) n FROM mail_events WHERE household=? AND ts>=?", (household, since))[0]["n"]
    cl = store.q("SELECT COUNT(*) n FROM mail_clusters WHERE household=? AND ts>=?", (household, since))[0]["n"]
    return {"connected": int(acc) > 0, "accounts": int(acc), "events_week": int(ev), "clusters_week": int(cl)}


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                        f"<title>{html.escape(title)}</title><style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;"
                        f"padding:0 1rem;font-size:1.2rem;line-height:1.5}}</style></head><body><h1>{html.escape(title)}</h1>"
                        f"<p>{html.escape(body)}</p></body></html>")


def mount(r, deps: dict):
    store = deps["store"]
    device_auth, require_auth = deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    either = device_or_admin(device_auth, require_auth)
    mb = Mailbox(store, deps, env=deps.get("mail_env"), transport=deps.get("mail_transport"), redirect_uri=deps.get("mail_redirect_uri"))
    deps.setdefault("mailbox", mb)              # "My exposure" asks it whether a typed email is this phone's own mailbox

    @r.get("/api/f/mail/status")
    async def status(device: str | None = Depends(either)):
        return mb.status(household_for(deps, device), device)

    @r.get("/api/f/mail/connect")
    async def connect(provider: str = "gmail", device: str = Depends(device_auth)):
        store.touch_device(device)
        return mb.connect(device, household_for(deps, device), provider.strip().lower())

    @r.get("/api/f/mail/callback", response_class=HTMLResponse)
    async def callback(request: Request):
        q = request.query_params
        try:
            res = await mb.callback(q.get("code"), q.get("state"), q.get("error"))
        except HTTPException as exc:
            if exc.status_code == 404:
                raise
            return _page("Not connected", str(exc.detail))
        if res.get("cancelled"):
            return _page("Nothing changed", "The connection was cancelled. Guardian has no access to the mailbox. You can close this page.")
        if res.get("provider") == WATCH:
            return _page("Watch mailbox linked", "Guardian can now read the Email Trail watch mailbox and add its own labels to "
                                                 "messages. It never sends, deletes or moves mail. You can close this page.")
        return _page("Connected", "Guardian can now read the mailbox (read-only) to watch for account-takeover emails. "
                                  "You can close this page and go back to the Guardian app.")

    @r.get("/api/f/mail/recent")
    async def recent(device: str | None = Depends(either)):
        return mb.recent(household_for(deps, device), device)

    @r.post("/api/f/mail/disconnect")
    async def disconnect(device: str = Depends(device_auth)):
        return await mb.disconnect(device)

    return mb
