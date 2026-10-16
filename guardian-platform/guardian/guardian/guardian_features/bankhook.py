"""Bank hook (Part 3: #2, Fifth Third-style B2B2C).

A bank or credit union can ask Guardian, from inside its own app, "should this transfer go ahead?"
before the money moves. The bank never learns who the family is: it holds only an opaque
*household token* the family created in Guardian and can revoke at any time. Guardian never learns
the account, the payee or the exact amount: the bank sends an amount bucket, the payment method,
whether the recipient is new, and (optionally) the person's answers to the payment-pause questions.

The decision reuses the payment pause exactly as the phone does (`payment_pause.assess`), with the
household's armed state (a remote-control session, a crypto ATM...) forcing "stop", and the money
watch's last-24-hours warnings turning "money to someone new" into a stop as well.

Partner authentication (no bearer token — the bank is a server, not a phone):
    env BANK_PARTNER_KEYS = "fifththird:<secret>,other:<secret>"   (id:secret, comma separated)
    headers  X-Guardian-Key-Id, X-Guardian-Timestamp (unix seconds), X-Guardian-Nonce (16+ chars, never reused),
             X-Guardian-Signature = hex( HMAC-SHA256( secret, timestamp + "\\n" + nonce + "\\n" + raw body ) )
    The timestamp must be within 5 minutes of the server clock; a nonce seen before (within 10 minutes) is refused.
    Unconfigured (no BANK_PARTNER_KEYS) -> 503 with a plain explanation.

Routes:
    GET    /api/f/pay/openapi.json       public — OpenAPI 3.1 for /api/f/pay/* and /api/f/bank/*
    POST   /api/f/bank/link              device — create a household token (shown once)
    GET    /api/f/bank/link              device or admin — {linked, links: [{id, created, label, prefix, revoked, ...}]}
    DELETE /api/f/bank/link              device or admin — revoke every link of the household
    DELETE /api/f/bank/link/{id}         device or admin — revoke one
    POST   /api/f/bank/pretransfer       partner key — {household_token, amount_bucket, method, recipient_new, answers?}
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time

from fastapi import Body, Depends, HTTPException, Request

from . import payment_pause
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.bankhook")

SCHEMA = """
CREATE TABLE IF NOT EXISTS bank_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT, token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL, label TEXT, created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
    last_used INTEGER, uses INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS bank_nonces (
    key_id TEXT NOT NULL, nonce TEXT NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY (key_id, nonce));
CREATE TABLE IF NOT EXISTS bank_pretransfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, link_id INTEGER, key_id TEXT, ts INTEGER NOT NULL,
    method TEXT, amount_bucket TEXT, recipient_new INTEGER, decision TEXT NOT NULL, armed INTEGER NOT NULL);
"""

WINDOW_S = 5 * 60
NONCE_KEEP_S = 10 * 60
MIN_NONCE_LEN = 16
TOKEN_PREFIX = "gh_"
MAX_BODY = 16 * 1024
NEW_RECIPIENT_BUMP = 15
UNCONFIGURED = ("The bank connection is not switched on for this Guardian yet. The family's own phone checks still work; "
                "a bank can only ask once a partner key is set up on the home PC.")


# ---------------- partner keys + signatures ----------------
def partner_keys(env: dict | None = None) -> dict[str, str]:
    raw = (env if env is not None else os.environ).get("BANK_PARTNER_KEYS", "") or ""
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        kid, secret = part.split(":", 1)
        if kid.strip() and secret.strip():
            out[kid.strip()] = secret.strip()
    return out


def sign(secret: str, timestamp: int | str, nonce: str, body: bytes) -> str:
    """What a partner computes and puts in X-Guardian-Signature."""
    msg = f"{timestamp}\n{nonce}\n".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_request(store, keys: dict[str, str], headers, body: bytes, now: int | None = None) -> str:
    """Check key id, timestamp window, nonce freshness and signature. Returns the key id or raises 401/503."""
    if not keys:
        raise HTTPException(503, UNCONFIGURED)
    now = now or int(time.time())
    kid = (headers.get("x-guardian-key-id") or "").strip()
    ts_raw = (headers.get("x-guardian-timestamp") or "").strip()
    nonce = (headers.get("x-guardian-nonce") or "").strip()
    sig = (headers.get("x-guardian-signature") or "").strip().lower()
    if not kid or kid not in keys:
        raise HTTPException(401, "Unknown partner key")
    try:
        ts = int(float(ts_raw))
    except ValueError:
        raise HTTPException(401, "Missing or bad X-Guardian-Timestamp") from None
    if abs(now - ts) > WINDOW_S:
        raise HTTPException(401, "Request is too old or too far ahead (5-minute window)")
    if len(nonce) < MIN_NONCE_LEN or len(nonce) > 128:
        raise HTTPException(401, "X-Guardian-Nonce must be 16 to 128 characters")
    expected = sign(keys[kid], ts, nonce, body)
    if not sig or not hmac.compare_digest(expected, sig):
        raise HTTPException(401, "Signature does not match")
    store.x("DELETE FROM bank_nonces WHERE ts<?", (now - NONCE_KEEP_S,))
    if store.q("SELECT 1 FROM bank_nonces WHERE key_id=? AND nonce=?", (kid, nonce)):
        raise HTTPException(401, "This request was already seen (replay)")
    store.x("INSERT INTO bank_nonces(key_id,nonce,ts) VALUES(?,?,?)", (kid, nonce, now))
    return kid


# ---------------- household tokens ----------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_link(store, household: str, device: str | None, label: str | None = None) -> dict:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = int(time.time())
    lid = store.x("INSERT INTO bank_links(household,device,token_hash,token_prefix,label,created) VALUES(?,?,?,?,?,?)",
                  (household, device, _hash(token), token[:8], (label or "").strip()[:60] or None, now))
    return {"id": lid, "household_token": token, "prefix": token[:8], "label": (label or "").strip()[:60] or None,
            "created": now,
            "note": "Give this to your bank's Guardian setting once. It is shown only now; you can revoke it here any time."}


def list_links(store, household: str) -> list[dict]:
    return [{"id": r["id"], "prefix": r["token_prefix"], "label": r["label"], "created": r["created"],
             "revoked": bool(r["revoked"]), "last_used": r["last_used"], "uses": r["uses"]}
            for r in store.q("SELECT * FROM bank_links WHERE household=? ORDER BY created", (household,))]


def revoke_all(store, household: str) -> int:
    n = store.q("SELECT COUNT(*) n FROM bank_links WHERE household=? AND revoked=0", (household,))[0]["n"]
    store.x("UPDATE bank_links SET revoked=1 WHERE household=? AND revoked=0", (household,))
    return int(n)


def revoke_link(store, household: str, lid: int) -> bool:
    if not store.q("SELECT 1 FROM bank_links WHERE id=? AND household=?", (lid, household)):
        return False
    store.x("UPDATE bank_links SET revoked=1 WHERE id=? AND household=?", (lid, household))
    return True


def resolve_token(store, token: str) -> dict | None:
    token = (token or "").strip()
    if not token.startswith(TOKEN_PREFIX):
        return None
    r = store.q("SELECT id, household, revoked FROM bank_links WHERE token_hash=?", (_hash(token),))
    if not r or r[0]["revoked"]:
        return None
    return {"id": r[0]["id"], "household": r[0]["household"]}


# ---------------- the decision ----------------
def decide(store, household: str, amount_bucket: str, method: str, recipient_new: bool, answers: dict | None,
           now: int | None = None) -> dict:
    now = now or int(time.time())
    armed_reason = payment_pause.armed_reason(store, household)
    a = payment_pause.assess({k: bool(v) for k, v in (answers or {}).items()}, method, amount_bucket, armed_reason=armed_reason)
    reasons = list(a["reasons"])
    score, hard = a["score"], a["hard"]
    if recipient_new:
        warnings = _money_warnings(store, household, now)
        if warnings:
            reasons.insert(0, "Money would go to someone new right after " + warnings + ".")
            hard = True
        else:
            reasons.append("The money is going to someone new.")
            score = min(100, score + NEW_RECIPIENT_BUMP)
    score = 100 if hard else score
    decision = "stop" if score >= 70 else "slow_down" if score >= 40 else "go"
    message = {
        "stop": "Stop. This has the signs of a scam. Please pause this transfer and call a family member before sending anything.",
        "slow_down": "Take 30 minutes. Call the person or company back on a number you already have, not one they gave you.",
        "go": "This looks ordinary. You're good to go.",
    }[decision]
    if armed_reason:
        message = a["message"]
    return {"decision": decision, "armed": bool(armed_reason), "reasons": reasons, "cool_off_minutes": payment_pause.COOL_OFF_MIN[decision],
            "message": message, "score": score}


def _money_warnings(store, household: str, now: int) -> str:
    try:
        from . import moneywatch
    except ImportError:
        return ""
    devices = [r["device"] for r in store.q("SELECT DISTINCT device FROM money_events WHERE household=?", (household,))]
    devices += [r["device"] for r in store.q("SELECT device FROM device_meta")]
    found: list[str] = []
    for d in dict.fromkeys(devices):
        found += moneywatch.recent_warnings(store, household, d, now)
    found = list(dict.fromkeys(found))
    return moneywatch._join(found) if found else ""


def summary(store, household: str) -> dict:
    since = int(time.time()) - 7 * 86400
    links = store.q("SELECT COUNT(*) n FROM bank_links WHERE household=? AND revoked=0", (household,))[0]["n"]
    pt = store.q("SELECT COUNT(*) n, COALESCE(SUM(decision='stop'),0) s FROM bank_pretransfers WHERE household=? AND ts>=?",
                 (household, since))[0]
    return {"links": int(links), "pretransfers_week": int(pt["n"]), "stops_week": int(pt["s"]),
            "configured": bool(partner_keys())}


# ---------------- OpenAPI 3.1 (hand written: this is the document a partner integrates against) ----------------
def openapi_document(server_url: str = "") -> dict:
    sig = {"type": "apiKey", "in": "header", "name": "X-Guardian-Signature",
           "description": ("hex(HMAC-SHA256(secret, timestamp + \"\\n\" + nonce + \"\\n\" + raw request body)). Send also "
                           "X-Guardian-Key-Id, X-Guardian-Timestamp (unix seconds, within 5 minutes) and X-Guardian-Nonce "
                           "(16-128 characters, never reused; a repeat within 10 minutes is refused).")}
    bearer = {"type": "http", "scheme": "bearer", "description": "A linked family phone's device token."}
    decision = {"type": "object", "required": ["decision", "armed", "reasons", "cool_off_minutes", "message"],
                "properties": {"decision": {"type": "string", "enum": ["go", "slow_down", "stop"]},
                               "armed": {"type": "boolean", "description": "The household payment pause is on (a remote-control session or crypto ATM was seen)."},
                               "reasons": {"type": "array", "items": {"type": "string"}, "description": "Plain English, for the person."},
                               "cool_off_minutes": {"type": "integer", "description": "0 go, 30 slow_down, 1440 stop."},
                               "message": {"type": "string"}, "score": {"type": "integer", "minimum": 0, "maximum": 100}}}
    pretransfer = {"type": "object", "required": ["household_token", "amount_bucket", "method"],
                   "properties": {"household_token": {"type": "string", "description": "Opaque token the family created in Guardian (POST /api/f/bank/link). Never an account or a person."},
                                  "amount_bucket": {"type": "string", "enum": list(payment_pause.AMOUNT_RISK)},
                                  "method": {"type": "string", "enum": list(payment_pause.METHOD_RISK)},
                                  "recipient_new": {"type": "boolean", "default": False},
                                  "answers": {"type": "object", "additionalProperties": {"type": "boolean"},
                                              "description": "Optional yes/no answers keyed by question id from GET /api/f/pay/questions."}}}
    error = {"type": "object", "properties": {"detail": {"type": "string"}}}
    err = lambda d: {"description": d, "content": {"application/json": {"schema": error}}}  # noqa: E731
    ok = lambda schema, d="OK": {"description": d, "content": {"application/json": {"schema": schema}}}  # noqa: E731
    doc = {
        "openapi": "3.1.0",
        "info": {"title": "Guardian Security Center — payment pause and bank hook", "version": "1.0.0",
                 "summary": "Ask the family's Guardian before money leaves.",
                 "description": ("Privacy: Guardian receives an amount bucket, a payment method and whether the recipient is new. "
                                 "It never receives account numbers, payee names or exact amounts, and the bank never learns "
                                 "who the household is (the token is opaque and revocable).")},
        "servers": [{"url": server_url or "/"}],
        "components": {"securitySchemes": {"partnerSignature": sig, "deviceToken": bearer},
                       "schemas": {"Decision": decision, "PreTransferRequest": pretransfer, "Error": error}},
        "paths": {
            "/api/f/bank/pretransfer": {"post": {
                "operationId": "bankPreTransfer", "summary": "Should this transfer go ahead?", "security": [{"partnerSignature": []}],
                "parameters": [
                    {"name": "X-Guardian-Key-Id", "in": "header", "required": True, "schema": {"type": "string"}},
                    {"name": "X-Guardian-Timestamp", "in": "header", "required": True, "schema": {"type": "integer"}},
                    {"name": "X-Guardian-Nonce", "in": "header", "required": True, "schema": {"type": "string", "minLength": 16, "maxLength": 128}},
                ],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/PreTransferRequest"}}}},
                "responses": {"200": ok({"$ref": "#/components/schemas/Decision"}, "The decision"),
                              "400": err("Bad body"), "401": err("Bad key, signature, timestamp, nonce or household token"),
                              "503": err("The bank connection is not configured on this Guardian")}}},
            "/api/f/bank/link": {
                "post": {"operationId": "createHouseholdToken", "summary": "Family: create a household token (shown once)",
                         "security": [{"deviceToken": []}],
                         "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"label": {"type": "string"}}}}}},
                         "responses": {"200": ok({"type": "object", "properties": {"id": {"type": "integer"}, "household_token": {"type": "string"},
                                                                                    "prefix": {"type": "string"}, "label": {"type": ["string", "null"]},
                                                                                    "created": {"type": "integer"}, "note": {"type": "string"}}})}},
                "get": {"operationId": "listHouseholdTokens", "summary": "Family: list links (prefix only)", "security": [{"deviceToken": []}],
                        "responses": {"200": ok({"type": "object", "properties": {"linked": {"type": "boolean"},
                                                                                    "links": {"type": "array", "items": {"type": "object"}}}})}},
                "delete": {"operationId": "revokeAllHouseholdTokens", "summary": "Family: revoke every link", "security": [{"deviceToken": []}],
                           "responses": {"200": ok({"type": "object", "properties": {"ok": {"type": "boolean"}, "revoked": {"type": "integer"}}})}}},
            "/api/f/bank/link/{id}": {"delete": {
                "operationId": "revokeHouseholdToken", "summary": "Family: revoke a link", "security": [{"deviceToken": []}],
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {"200": ok({"type": "object", "properties": {"ok": {"type": "boolean"}, "id": {"type": "integer"}}}), "404": err("No such link")}}},
            "/api/f/pay/questions": {"get": {
                "operationId": "payQuestions", "summary": "The payment-pause questions, methods and amount buckets", "security": [{"deviceToken": []}],
                "responses": {"200": ok({"type": "object", "properties": {
                    "questions": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}},
                    "methods": {"type": "array", "items": {"type": "string"}}, "amounts": {"type": "array", "items": {"type": "string"}}}})}}},
            "/api/f/pay/assess": {"post": {
                "operationId": "payAssess", "summary": "Phone: go / slow_down / stop", "security": [{"deviceToken": []}],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "properties": {
                    "answers": {"type": "object", "additionalProperties": {"type": "boolean"}},
                    "method": {"type": "string", "enum": list(payment_pause.METHOD_RISK)},
                    "amount": {"type": "string", "enum": list(payment_pause.AMOUNT_RISK)}}}}}},
                "responses": {"200": ok({"type": "object", "properties": {
                    "score": {"type": "integer"}, "decision": {"type": "string", "enum": ["go", "slow_down", "stop"]},
                    "reasons": {"type": "array", "items": {"type": "string"}}, "message": {"type": "string"},
                    "cool_off_minutes": {"type": "integer"}, "notify_contact": {"type": "boolean"}, "category": {"type": "string"}}})}}},
            "/api/f/pay/status": {"get": {
                "operationId": "payStatus", "summary": "Is the household payment pause armed?", "security": [{"deviceToken": []}],
                "responses": {"200": ok({"type": "object", "properties": {"armed_until": {"type": ["integer", "null"]}, "reason": {"type": ["string", "null"]}}})}}},
            "/api/f/pay/openapi.json": {"get": {"operationId": "openapi", "summary": "This document", "security": [],
                                                 "responses": {"200": {"description": "OpenAPI 3.1 JSON"}}}},
        },
    }
    return doc


def mount(r, deps: dict):
    store, notify = deps["store"], deps["notify"]
    device_auth, require_auth = deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    store.ensure(payment_pause.SCHEMA)
    either = device_or_admin(device_auth, require_auth)
    env = deps.get("bank_env")                     # tests inject {"BANK_PARTNER_KEYS": ...}; None = process env
    settings = deps.get("settings")
    public = f"https://{settings.public_host}" if getattr(settings, "public_host", "") else ""

    @r.get("/api/f/pay/openapi.json")
    async def openapi_json():
        return openapi_document(public)

    @r.post("/api/f/bank/link")
    async def link(body: dict = Body(default={}), device: str = Depends(device_auth)):
        store.touch_device(device)
        return create_link(store, household_for(deps, device), device, str(body.get("label")) if body.get("label") else None)

    @r.get("/api/f/bank/link")
    async def links(device: str | None = Depends(either)):
        rows = list_links(store, household_for(deps, device))
        return {"linked": any(not x["revoked"] for x in rows), "links": rows, "configured": bool(partner_keys(env))}

    @r.delete("/api/f/bank/link")
    async def unlink_all(device: str | None = Depends(either)):
        n = revoke_all(store, household_for(deps, device))
        return {"ok": True, "revoked": n, "linked": False,
                "message": "Your bank can no longer ask Guardian about transfers. Create a new link any time."}

    @r.delete("/api/f/bank/link/{lid}")
    async def unlink(lid: int, device: str | None = Depends(either)):
        if not revoke_link(store, household_for(deps, device), lid):
            raise HTTPException(404, "No such link")
        return {"ok": True, "id": lid}

    @r.post("/api/f/bank/pretransfer")
    async def pretransfer(request: Request):
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(400, "Body too large")
        kid = verify_request(store, partner_keys(env), request.headers, raw)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, "Body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "Body must be a JSON object")
        link_row = resolve_token(store, str(body.get("household_token", "")))
        if not link_row:
            raise HTTPException(401, "Unknown or revoked household token")
        bucket = str(body.get("amount_bucket", "100_999"))
        method = str(body.get("method", "other"))
        if bucket not in payment_pause.AMOUNT_RISK:
            raise HTTPException(400, "amount_bucket must be one of " + ", ".join(payment_pause.AMOUNT_RISK))
        if method not in payment_pause.METHOD_RISK:
            raise HTTPException(400, "method must be one of " + ", ".join(payment_pause.METHOD_RISK))
        answers = body.get("answers") if isinstance(body.get("answers"), dict) else {}
        recipient_new = bool(body.get("recipient_new"))
        household = link_row["household"]
        d = decide(store, household, bucket, method, recipient_new, answers)
        now = int(time.time())
        store.x("UPDATE bank_links SET last_used=?, uses=uses+1 WHERE id=?", (now, link_row["id"]))
        store.x("INSERT INTO bank_pretransfers(household,link_id,key_id,ts,method,amount_bucket,recipient_new,decision,armed) VALUES(?,?,?,?,?,?,?,?,?)",
                (household, link_row["id"], kid, now, method, bucket, int(recipient_new), d["decision"], int(d["armed"])))
        if d["decision"] == "stop":
            dev = store.q("SELECT device FROM bank_links WHERE id=?", (link_row["id"],))[0]["device"] or household
            await call(notify, dev, "payment_bank", "The bank asked Guardian before a transfer and it was stopped because it had "
                       "the signs of a scam. Please give them a call.", escalate=True)
        return {"decision": d["decision"], "armed": d["armed"], "reasons": d["reasons"], "cool_off_minutes": d["cool_off_minutes"],
                "message": d["message"], "score": d["score"]}

    return {"routes": ["/api/f/pay/openapi.json", "/api/f/bank/link", "/api/f/bank/link/{id}", "/api/f/bank/pretransfer"]}
