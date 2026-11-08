"""Accounts, onboarding and billing — the layer that turns one household into a product.

Model
    households   the unit of protection and the unit of billing. One plan, N devices, N contacts.
    users        people who can sign in. Roles: owner (pays, approves), contact (gets holds, can approve),
                 member (protected, sees their own devices). The adult child is usually owner+contact;
                 mom and dad are members. That matches who actually pays.
    invites      a code the owner sends to add a contact or member without sharing a password.
    plans        free (1 device, no holds), family ($6/mo: 6 devices, trusted-contact holds, call screening),
                 plus ($9/mo: 15 devices, desktop sentinel, priority review). Numbers live in PLANS; edit freely.

Onboarding is a state machine stored per household:
    account -> plan -> contact -> devices -> dns -> done
The onboarding page (/onboard) reads `GET /api/accounts/me` and shows the next step; every step is
idempotent so a person can close the tab and come back.

Billing is Stripe Checkout + a webhook, talked to over plain HTTPS (no SDK). With STRIPE_SECRET_KEY unset,
plan changes just apply — that is the self-hosted / family mode, and it is the default.

Routes
    POST /api/accounts/signup        {email, password, household_name}     -> sets cookie, creates owner
    POST /api/accounts/login         {email, password}
    POST /api/accounts/logout
    GET  /api/accounts/me            household, role, plan, onboarding step, devices, contacts, limits
    POST /api/accounts/invite        {role: contact|member, name}          -> {code, url}
    POST /api/accounts/accept        {code, email, password}               -> joins household, sets cookie
    POST /api/accounts/contact       {name, ntfy_topic|phone_hint}         -> trusted contact record
    POST /api/accounts/step          {step}                                -> marks an onboarding step done
    GET  /api/billing/plans
    POST /api/billing/checkout       {plan}  -> {url} (Stripe) or {ok, plan} (self-hosted)
    POST /api/billing/webhook        Stripe events (signature verified)
    POST /api/billing/portal         -> {url} Stripe customer portal
    GET  /onboard                    the onboarding page

Passwords: scrypt (stdlib), per-user salt. Sessions: HMAC cookie like the admin dashboard, but
carrying the user id. The existing admin password keeps working for /center and the household page;
account sessions are accepted there too once the owner has signed up (see integrate.py).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

log = logging.getLogger("guardian.accounts")
STATIC = Path(__file__).resolve().parents[1] / "static"
USER_COOKIE = "guardian_user"
USER_TTL = 7 * 86400              # an owner/contact session is worth the admin password: same week as the admin cookie
STEPS = ("account", "plan", "contact", "devices", "dns", "done")

PLANS: dict[str, dict] = {
    "free":   {"label": "Free",   "price_month": 0, "devices": 1,  "holds": False, "calls": False, "agent": False,
               "blurb": "Blocks known scam sites on one device."},
    "family": {"label": "Family", "price_month": 6, "devices": 6,  "holds": True,  "calls": True,  "agent": False,
               "blurb": "Whole household. Suspicious sites are held for a trusted contact. Scam-call screening."},
    "plus":   {"label": "Plus",   "price_month": 9, "devices": 15, "holds": True,  "calls": True,  "agent": True,
               "blurb": "Everything in Family, plus the desktop sentinel and priority review of held sites."},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS households (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT NOT NULL DEFAULT 'free',
    step TEXT NOT NULL DEFAULT 'plan',
    stripe_customer TEXT,
    stripe_subscription TEXT,
    plan_status TEXT NOT NULL DEFAULT 'active',    -- active | past_due | canceled
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    household_id INTEGER NOT NULL,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,                             -- owner | contact | member
    pw_salt BLOB NOT NULL, pw_hash BLOB NOT NULL,
    created_at REAL NOT NULL, last_login REAL
);
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY, household_id INTEGER NOT NULL, role TEXT NOT NULL, name TEXT NOT NULL,
    created_at REAL NOT NULL, expires_at REAL NOT NULL, used_by INTEGER
);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY, household_id INTEGER NOT NULL, name TEXT NOT NULL,
    ntfy_topic TEXT, phone_hint TEXT, user_id INTEGER, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS billing_events (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, type TEXT NOT NULL, household_id INTEGER, payload TEXT NOT NULL
);
"""


# ---------------------------------------------------------------- models
class SignupBody(BaseModel):
    email: str = Field(max_length=120, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=200)
    household_name: str = Field(min_length=1, max_length=60)
    name: str = Field(default="", max_length=60)


class LoginBody(BaseModel):
    email: str = Field(max_length=120, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=1, max_length=200)


class InviteBody(BaseModel):
    role: str = Field(pattern=r"^(contact|member)$")
    name: str = Field(min_length=1, max_length=60)


class AcceptBody(BaseModel):
    code: str = Field(min_length=6, max_length=40)
    email: str = Field(max_length=120, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=200)


class ContactBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    ntfy_topic: Optional[str] = Field(default=None, max_length=80, pattern=r"^[A-Za-z0-9_\-]*$")
    phone_hint: Optional[str] = Field(default=None, max_length=20)


class StepBody(BaseModel):
    step: str = Field(pattern="^(" + "|".join(STEPS) + ")$")


class CheckoutBody(BaseModel):
    plan: str = Field(pattern="^(" + "|".join(PLANS) + ")$")


# ---------------------------------------------------------------- store
def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


class AccountStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()

    def _row(self, sql, args=()):
        cur = self.conn.execute(sql, args)
        r = cur.fetchone()
        return dict(zip([c[0] for c in cur.description], r)) if r else None

    def _rows(self, sql, args=()):
        cur = self.conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def create_household(self, name: str) -> int:
        return self.conn.execute("INSERT INTO households(name, created_at) VALUES (?,?)", (name.strip(), time.time())).lastrowid

    def create_user(self, household_id: int, email: str, password: str, role: str, name: str = "") -> int:
        salt = secrets.token_bytes(16)
        try:
            uid = self.conn.execute(
                "INSERT INTO users(household_id, email, name, role, pw_salt, pw_hash, created_at) VALUES (?,?,?,?,?,?,?)",
                (household_id, email.lower(), name.strip()[:60], role, salt, _hash(password, salt), time.time())).lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(409, "That email already has an account")
        self.conn.commit()
        return uid

    def verify(self, email: str, password: str) -> dict | None:
        u = self._row("SELECT * FROM users WHERE email=?", (email.lower(),))
        if not u or not hmac.compare_digest(_hash(password, u["pw_salt"]), u["pw_hash"]):
            return None
        self.conn.execute("UPDATE users SET last_login=? WHERE id=?", (time.time(), u["id"]))
        self.conn.commit()
        return u

    def user(self, uid: int) -> dict | None:
        return self._row("SELECT id, household_id, email, name, role FROM users WHERE id=?", (uid,))

    def household(self, hid: int) -> dict | None:
        return self._row("SELECT * FROM households WHERE id=?", (hid,))

    def invite(self, hid: int, role: str, name: str) -> str:
        code = secrets.token_urlsafe(9)
        self.conn.execute("INSERT INTO invites(code, household_id, role, name, created_at, expires_at) VALUES (?,?,?,?,?,?)",
                          (code, hid, role, name, time.time(), time.time() + 7 * 86400))
        self.conn.commit()
        return code

    def accept(self, code: str, email: str, password: str) -> dict:
        inv = self._row("SELECT * FROM invites WHERE code=? AND used_by IS NULL AND expires_at>?", (code, time.time()))
        if not inv:
            raise HTTPException(404, "That invite code is not valid any more")
        uid = self.create_user(inv["household_id"], email, password, inv["role"], inv["name"])
        self.conn.execute("UPDATE invites SET used_by=? WHERE code=?", (uid, code))
        if inv["role"] == "contact":
            self.conn.execute("INSERT INTO contacts(household_id, name, user_id, created_at) VALUES (?,?,?,?)",
                              (inv["household_id"], inv["name"], uid, time.time()))
        self.conn.commit()
        return self.user(uid)

    def set_contact(self, hid: int, name: str, ntfy_topic: str | None, phone_hint: str | None) -> int:
        cid = self.conn.execute("INSERT INTO contacts(household_id, name, ntfy_topic, phone_hint, created_at) VALUES (?,?,?,?,?)",
                                (hid, name, ntfy_topic, phone_hint, time.time())).lastrowid
        self.conn.commit()
        return cid

    def contacts(self, hid: int) -> list[dict]:
        return self._rows("SELECT id, name, ntfy_topic, phone_hint, user_id FROM contacts WHERE household_id=? ORDER BY id", (hid,))

    def members(self, hid: int) -> list[dict]:
        return self._rows("SELECT id, email, name, role FROM users WHERE household_id=? ORDER BY id", (hid,))

    def set_step(self, hid: int, step: str) -> None:
        cur = self.household(hid)["step"]
        if STEPS.index(step) >= STEPS.index(cur):
            self.conn.execute("UPDATE households SET step=? WHERE id=?", (step, hid))
            self.conn.commit()

    def set_plan(self, hid: int, plan: str, status: str = "active", customer: str | None = None, sub: str | None = None) -> None:
        self.conn.execute("UPDATE households SET plan=?, plan_status=?, stripe_customer=COALESCE(?, stripe_customer), "
                          "stripe_subscription=COALESCE(?, stripe_subscription) WHERE id=?", (plan, status, customer, sub, hid))
        self.conn.commit()

    def household_by_customer(self, customer: str) -> dict | None:
        return self._row("SELECT * FROM households WHERE stripe_customer=?", (customer,))

    def record_billing(self, event_id: str, etype: str, hid: int | None, payload: dict) -> bool:
        try:
            self.conn.execute("INSERT INTO billing_events(id, ts, type, household_id, payload) VALUES (?,?,?,?,?)",
                              (event_id, time.time(), etype, hid, json.dumps(payload)[:4000]))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False                                   # replayed webhook

    def counts(self) -> dict:
        return {"households": self.conn.execute("SELECT COUNT(*) FROM households").fetchone()[0],
                "users": self.conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "plans": dict(self.conn.execute("SELECT plan, COUNT(*) FROM households GROUP BY plan").fetchall())}


# ---------------------------------------------------------------- stripe (plain HTTPS)
class Stripe:
    def __init__(self, secret: str, webhook_secret: str, price_ids: dict[str, str], http: httpx.AsyncClient | None):
        self.secret, self.webhook_secret, self.price_ids, self.http = secret, webhook_secret, price_ids, http

    @property
    def enabled(self) -> bool:
        return bool(self.secret and self.http is not None)

    async def _post(self, path: str, data: dict) -> dict:
        r = await self.http.post("https://api.stripe.com/v1" + path, data=data, auth=(self.secret, ""), timeout=15)
        if r.status_code >= 400:
            try:                                                   # the body can carry the customer's email
                kind = (r.json().get("error") or {}).get("type", "")
            except ValueError:
                kind = ""
            log.warning("stripe %s -> %s %s", path, r.status_code, kind)
            raise HTTPException(502, "Billing service error")
        return r.json()

    async def checkout(self, hid: int, plan: str, email: str, base: str, customer: str | None) -> dict:
        data = {"mode": "subscription", "line_items[0][price]": self.price_ids[plan], "line_items[0][quantity]": "1",
                "success_url": f"{base}/onboard?paid=1", "cancel_url": f"{base}/onboard", "client_reference_id": str(hid),
                "metadata[household_id]": str(hid), "metadata[plan]": plan, "subscription_data[metadata][household_id]": str(hid),
                "subscription_data[metadata][plan]": plan}
        if customer:
            data["customer"] = customer
        else:
            data["customer_email"] = email
        return await self._post("/checkout/sessions", data)

    async def portal(self, customer: str, base: str) -> dict:
        return await self._post("/billing_portal/sessions", {"customer": customer, "return_url": f"{base}/onboard"})

    def verify(self, payload: bytes, sig_header: str, tolerance: int = 300) -> dict:
        """Stripe-Signature: t=..., v1=...  ->  HMAC-SHA256(secret, f"{t}.{payload}")"""
        pairs = [p.split("=", 1) for p in sig_header.split(",") if "=" in p]
        t = next((v for k, v in pairs if k.strip() == "t"), None)
        sigs = [v.strip() for k, v in pairs if k.strip() == "v1"]      # several during secret rotation
        if not t or not sigs or not t.strip().isdigit() or abs(time.time() - int(t)) > tolerance:
            raise HTTPException(400, "Bad signature timestamp")
        expected = hmac.new(self.webhook_secret.encode(), f"{t.strip()}.".encode() + payload, hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected, s) for s in sigs):
            raise HTTPException(400, "Bad signature")
        try:
            return json.loads(payload)
        except ValueError:
            raise HTTPException(400, "Bad payload")


# ---------------------------------------------------------------- mount
def mount_accounts(app: FastAPI, *, conn: sqlite3.Connection, session_secret: str, base_url: str,
                   http: httpx.AsyncClient | None = None, notify: Optional[Callable[[str, str], None]] = None,
                   require_admin: Optional[Callable] = None) -> dict:
    """require_admin: the dashboard's session dependency. Creating a household needs it, because an
    owner session is worth as much as the admin password everywhere else on the box. Set
    ACCOUNTS_OPEN_SIGNUP=1 only on a hosted deployment where accounts must NOT be admin-equivalent;
    in that mode account sessions never satisfy the admin check."""
    store = AccountStore(conn)
    open_signup = os.environ.get("ACCOUNTS_OPEN_SIGNUP", "0").strip().lower() in ("1", "true", "yes")
    login_attempts: dict[str, list[float]] = {}

    def throttle(key: str, limit: int = 5, window: float = 60.0) -> None:
        now = time.time()
        if len(login_attempts) > 5000:
            login_attempts.clear()
        hits = [t for t in login_attempts.get(key, []) if t > now - window]
        if len(hits) >= limit:
            raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
        hits.append(now)
        login_attempts[key] = hits
    stripe = Stripe(os.environ.get("STRIPE_SECRET_KEY", ""), os.environ.get("STRIPE_WEBHOOK_SECRET", ""),
                    {"family": os.environ.get("STRIPE_PRICE_FAMILY", ""), "plus": os.environ.get("STRIPE_PRICE_PLUS", "")}, http)
    base = (base_url or "").rstrip("/")

    def sign(payload: str) -> str:
        return hmac.new(session_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()

    def set_session(response: Response, uid: int, request: Request | None = None) -> None:
        exp = str(int(time.time()) + USER_TTL)
        response.set_cookie(USER_COOKIE, f"{uid}.{exp}.{sign(f'{uid}.{exp}')}", max_age=USER_TTL, httponly=True, samesite="strict",
                            secure=request is not None and request.url.scheme == "https", path="/")

    def current_user(request: Request) -> dict:
        tok = request.cookies.get(USER_COOKIE, "")
        try:
            uid, exp, sig = tok.split(".")
        except ValueError:
            raise HTTPException(401, "Sign in first")
        if not (exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, sign(f"{uid}.{exp}"))):
            raise HTTPException(401, "Sign in first")
        u = store.user(int(uid))
        if not u:
            raise HTTPException(401, "Sign in first")
        return u

    def owner(u: dict = Depends(current_user)) -> dict:
        if u["role"] != "owner":
            raise HTTPException(403, "Only the household owner can do that")
        return u

    def has_account_session(request: Request) -> bool:
        if open_signup:                       # hosted mode: accounts are never admin-equivalent
            return False
        try:
            return current_user(request)["role"] in ("owner", "contact")
        except HTTPException:
            return False

    app.state.account_session_ok = has_account_session
    app.state.accounts = store

    acc = APIRouter(prefix="/api/accounts", tags=["accounts"])

    @acc.post("/signup")
    def signup(body: SignupBody, request: Request, response: Response):
        if not open_signup:
            if require_admin is None:
                raise HTTPException(403, "Household creation is disabled on this box")
            try:
                require_admin(request)
            except HTTPException:
                raise HTTPException(403, "Sign in with the admin password first, then create the household")
        throttle("signup:" + (request.client.host if request.client else "?"), limit=10)
        hid = store.create_household(body.household_name)
        uid = store.create_user(hid, body.email, body.password, "owner", body.name)
        set_session(response, uid, request)
        return {"ok": True, "household_id": hid, "next": "plan"}

    @acc.post("/login")
    def login(body: LoginBody, request: Request, response: Response):
        throttle("login:" + (request.client.host if request.client else "?"))
        throttle("login:" + body.email.lower(), limit=10, window=300)
        u = store.verify(body.email, body.password)
        if not u:
            raise HTTPException(401, "Email or password doesn't match")
        set_session(response, u["id"], request)
        return {"ok": True, "role": u["role"]}

    @acc.post("/logout")
    def logout(response: Response):
        response.delete_cookie(USER_COOKIE)
        return {"ok": True}

    @acc.get("/me")
    def me(u: dict = Depends(current_user)):
        h = store.household(u["household_id"])
        plan = PLANS[h["plan"]]
        devices = conn.execute("SELECT COUNT(*) FROM api_devices WHERE revoked=0").fetchone()[0] if _table(conn, "api_devices") else 0
        lan = conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] if _table(conn, "devices") else 0
        return {"user": {k: u[k] for k in ("id", "email", "name", "role")},
                "household": {"id": h["id"], "name": h["name"], "plan": h["plan"], "plan_status": h["plan_status"], "step": h["step"]},
                "plan": plan, "limits": {"devices": plan["devices"], "devices_used": devices + lan},
                "contacts": store.contacts(h["id"]), "members": store.members(h["id"]),
                "billing": {"stripe": stripe.enabled, "portal": bool(h.get("stripe_customer"))},
                "steps": list(STEPS), "base_url": base}

    @acc.post("/invite")
    def invite(body: InviteBody, u: dict = Depends(owner)):
        code = store.invite(u["household_id"], body.role, body.name)
        return {"code": code, "url": f"{base}/onboard?invite={code}", "expires_days": 7}

    @acc.post("/accept")
    def accept(body: AcceptBody, request: Request, response: Response):
        throttle("accept:" + (request.client.host if request.client else "?"), limit=10)
        u = store.accept(body.code, body.email, body.password)
        set_session(response, u["id"], request)
        return {"ok": True, "role": u["role"], "household_id": u["household_id"]}

    @acc.post("/contact")
    def contact(body: ContactBody, u: dict = Depends(owner)):
        cid = store.set_contact(u["household_id"], body.name, body.ntfy_topic, body.phone_hint)
        store.set_step(u["household_id"], "contact")
        return {"id": cid}

    @acc.post("/step")
    def step(body: StepBody, u: dict = Depends(current_user)):
        store.set_step(u["household_id"], body.step)
        return {"ok": True, "step": store.household(u["household_id"])["step"]}

    app.include_router(acc)

    bil = APIRouter(prefix="/api/billing", tags=["billing"])

    @bil.get("/plans")
    def plans():
        return {"plans": PLANS, "stripe": stripe.enabled}

    @bil.post("/checkout")
    async def checkout(body: CheckoutBody, u: dict = Depends(owner)):
        h = store.household(u["household_id"])
        if body.plan == "free" or not stripe.enabled:
            store.set_plan(h["id"], body.plan)
            store.set_step(h["id"], "plan")
            return {"ok": True, "plan": body.plan, "self_hosted": not stripe.enabled}
        if not stripe.price_ids.get(body.plan):
            raise HTTPException(503, f"No Stripe price configured for {body.plan}")
        s = await stripe.checkout(h["id"], body.plan, u["email"], base, h.get("stripe_customer"))
        return {"url": s.get("url")}

    @bil.post("/portal")
    async def portal(u: dict = Depends(owner)):
        h = store.household(u["household_id"])
        if not stripe.enabled or not h.get("stripe_customer"):
            raise HTTPException(404, "No billing account yet")
        return {"url": (await stripe.portal(h["stripe_customer"], base)).get("url")}

    @bil.post("/webhook")
    async def webhook(request: Request):
        if not stripe.webhook_secret:
            # An unsigned webhook would let anyone cancel plans and page the trusted contact.
            raise HTTPException(503, "STRIPE_WEBHOOK_SECRET is not set; webhooks are refused")
        payload = await request.body()
        event = stripe.verify(payload, request.headers.get("stripe-signature", ""))
        if not isinstance(event, dict):
            raise HTTPException(400, "Bad payload")
        etype, obj = str(event.get("type", "")), (event.get("data") or {}).get("object") or {}
        if not isinstance(obj, dict):
            obj = {}
        meta = obj.get("metadata") or {}
        if not isinstance(meta, dict):
            meta = {}
        raw_hid = meta.get("household_id") or obj.get("client_reference_id") or 0
        try:
            hid = int(raw_hid) or None
        except (TypeError, ValueError):
            hid = None
        if not hid and obj.get("customer"):
            h = store.household_by_customer(obj["customer"])
            hid = h["id"] if h else None
        if not store.record_billing(event.get("id", secrets.token_hex(8)), etype, hid, {"type": etype}):
            return {"ok": True, "replay": True}
        if hid and store.household(hid):
            if etype == "checkout.session.completed":
                store.set_plan(hid, meta.get("plan", "family"), "active", obj.get("customer"), obj.get("subscription"))
                store.set_step(hid, "plan")
            elif etype == "invoice.payment_failed":
                store.set_plan(hid, store.household(hid)["plan"], "past_due")
                if notify:
                    notify("Payment problem", "Security Center could not charge your card. Protection continues for 14 days.")
            elif etype == "customer.subscription.deleted":
                store.set_plan(hid, "free", "canceled")
            elif etype == "customer.subscription.updated" and obj.get("status") == "active" and meta.get("plan"):
                store.set_plan(hid, meta["plan"], "active")
        return {"ok": True}

    app.include_router(bil)

    @app.get("/onboard")
    def onboard_page():
        return FileResponse(STATIC / "onboard.html")

    @app.get("/api/qr")
    def qr(data: str, u: dict = Depends(current_user)):
        """PNG QR for a link code. Session-gated so it cannot be used as an open QR generator."""
        import io
        import qrcode
        img = qrcode.make(data[:600], box_size=6, border=2)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"cache-control": "no-store"})

    @app.get("/api/profile/ios")
    def ios_profile():
        """Apple configuration profile that turns on DNS-over-HTTPS to this box for every app on the phone."""
        host = base.replace("https://", "").replace("http://", "") or "guardian.local"
        uid = hashlib.sha256(host.encode()).hexdigest()
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>PayloadContent</key><array><dict>
    <key>DNSSettings</key><dict><key>DNSProtocol</key><string>HTTPS</string><key>ServerURL</key><string>https://{host}/dns-query</string></dict>
    <key>PayloadDescription</key><string>Sends DNS to Security Center so scam sites are blocked in every app.</string>
    <key>PayloadDisplayName</key><string>Security Center DNS</string>
    <key>PayloadIdentifier</key><string>com.guardian.securitycenter.dns.{uid[:8]}</string>
    <key>PayloadType</key><string>com.apple.dnsSettings.managed</string>
    <key>PayloadUUID</key><string>{uid[:8]}-{uid[8:12]}-{uid[12:16]}-{uid[16:20]}-{uid[20:32]}</string>
    <key>PayloadVersion</key><integer>1</integer>
  </dict></array>
  <key>PayloadDisplayName</key><string>Security Center</string>
  <key>PayloadIdentifier</key><string>com.guardian.securitycenter.{uid[:8]}</string>
  <key>PayloadRemovalDisallowed</key><false/>
  <key>PayloadType</key><string>Configuration</string>
  <key>PayloadUUID</key><string>{uid[32:40]}-{uid[40:44]}-{uid[44:48]}-{uid[48:52]}-{uid[52:64]}</string>
  <key>PayloadVersion</key><integer>1</integer>
</dict></plist>"""
        return Response(xml, media_type="application/x-apple-aspen-config",
                        headers={"content-disposition": 'attachment; filename="security-center.mobileconfig"'})

    return {"accounts": store, "stripe": stripe}


def _table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def plan_allows(store: AccountStore, feature: str) -> bool:
    """Feature gate for a single-household box: the first household's plan decides."""
    h = store._row("SELECT plan, plan_status FROM households ORDER BY id LIMIT 1")
    if not h:
        return True                                 # no accounts yet: legacy admin-password mode, everything on
    if h["plan_status"] == "canceled":
        return PLANS["free"].get(feature, False)
    return PLANS[h["plan"]].get(feature, False)
