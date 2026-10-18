"""Cards (Guardian 2): every card charge passes through the same approval check as every other purchase.

The card partner's issuing processor is not available yet (its API comes after the NDA), so the card side is an
adapter boundary plus a sandbox issuer. Nothing here holds a real card number, moves money or claims processor
certification.

    IssuerAdapter     the only seam: name, authorize(auth), set_controls(card_id, controls), list_cards(member)
    SandboxIssuer     virtual cards kept on the home PC (id, member, label, a random last 4, network "sandbox",
                      status, controls). The default.
    ProcessorAdapter  the documented stub for the partner's processor; every method raises NotImplementedError and
                      lists the questions the partner's documentation must answer.
    env CARD_ADAPTER = sandbox | processor   (default sandbox; tests inject deps["card_env"])

Real-time authorization webhook (the processor asks "approve this charge?"):
    POST /api/f/cards/authorize   signed exactly like the bank hook (common.verify_signed): X-Guardian-Key-Id,
        X-Guardian-Timestamp (within 5 minutes), X-Guardian-Nonce (16-128 chars, single use), X-Guardian-Signature =
        hex(HMAC-SHA256(secret, timestamp + "\\n" + nonce + "\\n" + raw body)); keys from
        env CARD_PARTNER_KEYS = "wallet1:<secret>,wallet2:<secret>". Unset -> 503 (the sandbox simulator still works).
    body {card_id, amount, currency?, merchant: {name, mcc?, country?}, txn_id}
    ->   {approved, decision: approved|declined, level, reason, request_id, pending?}
    Order: card status + controls (lock, per_txn_max, monthly_max, allow/block MCC, allowed merchants) -> a live
    approval for this card's member that matches merchant + amount (within tolerance) -> else purchases.evaluate
    (channel "card", rules only). An L2/L3 is a decline "approve it on your phone and try again" with the pending
    request kept, so the retry after the approval matches. The whole path answers within ANSWER_BUDGET_S (< 500 ms):
    evaluate is cut off by a timeout and the AI is never awaited here.

Routes (device = bearer phone token):
    POST /api/f/cards                     device {label, member?}            -> a sandbox virtual card
    GET  /api/f/cards                     device or admin                    -> {cards, adapter, partner_configured}
    POST /api/f/cards/{id}/controls       device or admin (caregivers barred) {locked?, per_txn_max?, monthly_max?,
                                          allow_mcc?, block_mcc?, allow_merchants?}
    GET  /api/f/cards/{id}/authorizations device or admin                    -> the card's last 50 answers
    POST /api/f/cards/{id}/simulate       device {merchant: {name, mcc?, country?}, amount, currency?}
                                          -> the full authorize path, no signature, `simulated: true` everywhere
    POST /api/f/cards/authorize           partner signature                  (above)

Privacy: an authorization keeps merchant name, MCC, country, amount and currency (budgeting needs them, Part 4),
never a card number; the card itself is a label and a random last 4.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from abc import ABC, abstractmethod

from fastapi import Body, Depends, HTTPException, Request

from . import agents as ag
from .common import call, device_or_admin, household_for, parse_partner_keys, verify_signed

log = logging.getLogger("guardian.features.cards")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY, household TEXT NOT NULL, member TEXT NOT NULL, created_by TEXT, label TEXT NOT NULL,
    last4 TEXT NOT NULL, network TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', controls_json TEXT NOT NULL,
    adapter TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS card_auths (
    id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL, household TEXT NOT NULL, member TEXT NOT NULL,
    ts INTEGER NOT NULL, txn_id TEXT, key_id TEXT, amount REAL NOT NULL, currency TEXT NOT NULL, merchant TEXT,
    mcc TEXT, country TEXT, approved INTEGER NOT NULL, decision TEXT NOT NULL, level TEXT, reason TEXT,
    request_id TEXT, matched INTEGER NOT NULL DEFAULT 0, simulated INTEGER NOT NULL DEFAULT 0, ms INTEGER);
CREATE INDEX IF NOT EXISTS card_auths_card ON card_auths(card_id, ts);
CREATE TABLE IF NOT EXISTS card_pending (
    request_id TEXT PRIMARY KEY, card_id TEXT NOT NULL, member TEXT NOT NULL, merchant TEXT NOT NULL, mcc TEXT,
    amount REAL NOT NULL, currency TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL, used_ts INTEGER);
CREATE TABLE IF NOT EXISTS card_nonces (
    key_id TEXT NOT NULL, nonce TEXT NOT NULL, ts INTEGER NOT NULL, PRIMARY KEY (key_id, nonce));
"""

ANSWER_BUDGET_S = 0.45                 # the processor needs an answer in < 500 ms
PENDING_TTL_S = 30 * 60                # a card / in-store approval waits 30 minutes (Part 4)
TXN_REPEAT_S = 10 * 60                 # the same txn_id again inside this window gets the same answer
RESTAURANT_MCC = {"5812", "5813", "5814"}
TIP_TOLERANCE = 0.20
MAX_BODY = 16 * 1024
UNCONFIGURED = ("The card partner connection is not switched on for this Guardian yet. The sandbox card simulator "
                "still works; a partner can only ask once CARD_PARTNER_KEYS is set up on the home PC.")
NOT_BUILT = ("The card partner connection is not finished yet: it needs the partner's processor documentation. "
             "Use CARD_ADAPTER=sandbox until then.")
CONTROL_KEYS = ("locked", "per_txn_max", "monthly_max", "allow_mcc", "block_mcc", "allow_merchants")


# ---------------- small helpers ----------------
def _mcc(v) -> str | None:
    s = str(v).strip() if v not in (None, "") else ""
    if not s:
        return None
    if not s.isdigit() or len(s) > 4:
        raise HTTPException(400, "mcc must be a 4-digit merchant category code")
    return s.zfill(4)


def _amount(v) -> float:
    try:
        a = round(float(v), 2)
    except (TypeError, ValueError):
        raise HTTPException(400, "amount must be a number") from None
    if not 0 < a <= 1_000_000:
        raise HTTPException(400, "amount must be more than 0")
    return a


def _merchant_key(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def merchant_matches(a: str, b: str) -> bool:
    ka, kb = _merchant_key(a), _merchant_key(b)
    return bool(ka and kb) and (ka == kb or (min(len(ka), len(kb)) >= 4 and (ka in kb or kb in ka)))


def tolerance_pct(mcc: str | None) -> float:
    """0 for an ordinary charge (the retry is for the same amount), 20 % at restaurants/bars for the tip."""
    return TIP_TOLERANCE if (mcc or "") in RESTAURANT_MCC else 0.0


def amount_matches(approved: float, charged: float, mcc: str | None) -> bool:
    return charged <= approved * (1 + tolerance_pct(mcc)) + 0.005 and charged >= approved * (1 - tolerance_pct(mcc)) - 0.005


def clean_controls(raw: dict, base: dict | None = None) -> dict:
    out = dict(base or {})
    if not isinstance(raw, dict):
        raise HTTPException(400, "controls must be an object")
    if "locked" in raw:
        out["locked"] = bool(raw["locked"])
    for k in ("per_txn_max", "monthly_max"):
        if k in raw:
            if raw[k] in (None, ""):
                out.pop(k, None)
                continue
            try:
                v = round(float(raw[k]), 2)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be an amount in dollars") from None
            if v < 0:
                raise HTTPException(400, f"{k} cannot be negative")
            out[k] = v
    for k in ("allow_mcc", "block_mcc"):
        if k in raw:
            vals = raw[k] or []
            if not isinstance(vals, list) or len(vals) > 200:
                raise HTTPException(400, f"{k} must be a list of up to 200 merchant category codes")
            out[k] = sorted({_mcc(x) for x in vals if _mcc(x)})
    if "allow_merchants" in raw:
        vals = raw["allow_merchants"] or []
        if not isinstance(vals, list) or len(vals) > 100:
            raise HTTPException(400, "allow_merchants must be a list of up to 100 shop names")
        out["allow_merchants"] = sorted({str(x).strip()[:80] for x in vals if str(x).strip()})
    return {k: out[k] for k in CONTROL_KEYS if k in out}


def _public(r) -> dict:
    c = json.loads(r["controls_json"])
    return {"id": r["id"], "member": r["member"], "label": r["label"], "last4": r["last4"], "network": r["network"],
            "status": r["status"], "locked": bool(c.get("locked")) or r["status"] == "locked", "controls": c,
            "created": r["created"], "adapter": r["adapter"]}


def card_row(store, card_id: str):
    r = store.q("SELECT * FROM cards WHERE id=?", (str(card_id),))
    return r[0] if r else None


def _month_start(now: float) -> int:
    t = time.localtime(now)
    return int(time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)))


# ---------------- the adapter boundary ----------------
class IssuerAdapter(ABC):
    """What Guardian needs from whoever issues the cards. Everything else (the decision) is issuer-agnostic:
    an adapter turns its issuer's authorization message into Guardian's `auth` dict and calls `decide_authorization`."""
    name = "abstract"

    def __init__(self, store, deps: dict):
        self.store, self.deps = store, deps

    @abstractmethod
    async def authorize(self, auth: dict) -> dict:
        """auth {card_id, amount, currency, merchant: {name, mcc?, country?}, txn_id, simulated?, key_id?}
        -> {approved: bool, reason, request_id, decision, level, ...}"""

    @abstractmethod
    async def set_controls(self, card_id: str, controls: dict) -> dict:
        """Apply controls (lock, limits, MCC lists, merchants) at the issuer; returns the controls now in force."""

    @abstractmethod
    async def list_cards(self, member: str | None) -> list[dict]:
        """The member's cards (None = every card of the household this adapter serves)."""

    async def create_card(self, household: str, member: str, label: str, created_by: str | None) -> dict:
        raise NotImplementedError("This issuer does not create cards from Guardian")


class SandboxIssuer(IssuerAdapter):
    """Virtual cards on the home PC. No card number exists; the last 4 are random; no money moves."""
    name = "sandbox"

    async def create_card(self, household: str, member: str, label: str, created_by: str | None) -> dict:
        label = (label or "").strip()[:40]
        if not label:
            raise HTTPException(400, "Give the card a name, like \"Groceries card\"")
        cid = "card_" + secrets.token_hex(8)
        self.store.x("INSERT INTO cards(id,household,member,created_by,label,last4,network,status,controls_json,adapter,created) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (cid, household, member, created_by, label, f"{secrets.randbelow(10000):04d}", "sandbox", "active",
                      json.dumps({"locked": False}), self.name, int(time.time())))
        return _public(card_row(self.store, cid))

    async def authorize(self, auth: dict) -> dict:
        card = card_row(self.store, auth.get("card_id", ""))
        return await decide_authorization(self.store, self.deps, card, auth)

    async def set_controls(self, card_id: str, controls: dict) -> dict:
        r = card_row(self.store, card_id)
        if not r:
            raise HTTPException(404, "No such card")
        c = clean_controls(controls, json.loads(r["controls_json"]))
        status = "locked" if c.get("locked") else "active"
        self.store.x("UPDATE cards SET controls_json=?, status=? WHERE id=?", (json.dumps(c), status, card_id))
        return c

    async def list_cards(self, member: str | None) -> list[dict]:
        rows = self.store.q("SELECT * FROM cards WHERE adapter=? ORDER BY created", (self.name,))
        return [_public(r) for r in rows if member is None or r["member"] == member]


class ProcessorAdapter(IssuerAdapter):
    """The card partner's issuing processor (a Marqeta-style program on a sponsor bank) — a STUB until the partner's
    API documentation arrives after the NDA. Nothing here is certified or talks to a processor.

    TODO (questions for the partner, from the partnership plan):
      * Sponsor bank: which bank sponsors the program, and what does it require of a decisioning partner (KYC on the
        cardholder, data retention, audit of our decision logs, dispute responsibilities)?
      * Real-time authorization decisions: is it a gateway/JIT-funding webhook that waits for us? What is the timeout
        (we answer in < 500 ms) and the stand-in rule when we do not answer (decline or approve)? Message format,
        signing (can they sign like X-Guardian-Signature, or do we verify theirs?), retries and idempotency key.
      * Controls API: which controls live at the processor (spend limits, MCC allow/block, merchant locks, card
        freeze) so they hold even when the home PC is offline, and how we push changes (`set_controls`).
      * Card display widget: the PCI-scoped iframe/SDK the app embeds to show the card number to its owner — Guardian
        must never see or store the number.
      * Disputes: how a member raises one from Guardian, what evidence (our approval record, cart hash) the processor
        accepts, and the chargeback timeline.
      * Card lifecycle: create / replace / close virtual and physical cards, and the cardholder ↔ member mapping.
    """
    name = "processor"

    async def authorize(self, auth: dict) -> dict:
        """TODO: translate the processor's authorization message into Guardian's auth dict, call
        decide_authorization, and answer in the processor's response format within its timeout."""
        raise NotImplementedError(NOT_BUILT)

    async def set_controls(self, card_id: str, controls: dict) -> dict:
        """TODO: map Guardian controls onto the processor's controls API (velocity / MCC / merchant / freeze)."""
        raise NotImplementedError(NOT_BUILT)

    async def list_cards(self, member: str | None) -> list[dict]:
        """TODO: list the cardholder's cards from the processor (token / last 4 / status only, never the number)."""
        raise NotImplementedError(NOT_BUILT)

    async def create_card(self, household: str, member: str, label: str, created_by: str | None) -> dict:
        """TODO: issue a virtual card through the processor once the cardholder is set up with the sponsor bank."""
        raise NotImplementedError(NOT_BUILT)


ADAPTERS = {"sandbox": SandboxIssuer, "processor": ProcessorAdapter}


def adapter_for(store, deps: dict) -> IssuerAdapter:
    env = deps.get("card_env") if deps.get("card_env") is not None else os.environ
    name = (env.get("CARD_ADAPTER") or "sandbox").strip().lower()
    if name not in ADAPTERS:
        log.warning("CARD_ADAPTER=%s is not known; using the sandbox", name)
        name = "sandbox"
    return ADAPTERS[name](store, deps)


def partner_keys(deps: dict) -> dict[str, str]:
    env = deps.get("card_env") if deps.get("card_env") is not None else os.environ
    return parse_partner_keys(env.get("CARD_PARTNER_KEYS", ""))


# ---------------- the decision (issuer-agnostic) ----------------
def _answer(approved: bool, level: str, reason: str, request_id: str | None = None, **extra) -> dict:
    return {"approved": approved, "decision": "approved" if approved else "declined", "level": level, "reason": reason,
            "request_id": request_id, **extra}


def _controls_check(store, card, amount: float, merchant: str, mcc: str | None, now: float) -> str | None:
    c = json.loads(card["controls_json"])
    if card["status"] == "closed":
        return "This card has been closed."
    if c.get("locked") or card["status"] == "locked":
        return "This card is locked. Unlock it in Guardian if you want to use it."
    if c.get("per_txn_max") is not None and amount > float(c["per_txn_max"]):
        return f"${amount:,.2f} is over this card's limit of ${float(c['per_txn_max']):,.2f} per purchase."
    if mcc and mcc in (c.get("block_mcc") or []):
        return "This card is set not to work at this kind of shop."
    if c.get("allow_mcc") and (not mcc or mcc not in c["allow_mcc"]):
        return "This card is set to work only at certain kinds of shops, and this is not one of them."
    if c.get("allow_merchants") and not any(merchant_matches(merchant, m) for m in c["allow_merchants"]):
        return "This card is set to work only at the shops on its list."
    if c.get("monthly_max") is not None:
        spent = store.q("SELECT COALESCE(SUM(amount),0) s FROM card_auths WHERE card_id=? AND approved=1 AND ts>=?",
                        (card["id"], _month_start(now)))[0]["s"]
        if float(spent) + amount > float(c["monthly_max"]):
            return (f"This would take the card past its monthly limit of ${float(c['monthly_max']):,.2f} "
                    f"(${float(spent):,.2f} used this month).")
    return None


def _match_live(store, deps: dict, card, amount: float, merchant: str, mcc: str | None, now: float) -> dict | None:
    """A live approval for this card's member matching merchant + amount. Returns an answer dict or None (no match)."""
    mod = ag.purchases_mod(deps)
    finder = getattr(mod, "find_live_approval", None) if mod is not None else None
    if callable(finder):                 # optional purchases.py hook: approvals made elsewhere (e.g. "I'm about to buy")
        try:
            hit = finder(store, deps, member=card["member"], merchant=merchant, amount=amount, mcc=mcc)
        except Exception:  # noqa: BLE001
            log.exception("find_live_approval failed")
            hit = None
        if hit and hit.get("approval_token"):
            v = mod.verify(store, deps, hit["approval_token"], hit.get("cart_hash"), amount, merchant, consume=True)
            if v.get("valid"):
                return _answer(True, "confirm", "You approved this in Guardian.", v.get("request_id") or hit.get("request_id"),
                               matched=True)
    rows = store.q("SELECT * FROM card_pending WHERE card_id=? AND used_ts IS NULL AND expires>? ORDER BY created DESC",
                   (card["id"], int(now)))
    for p in rows:
        if not (merchant_matches(merchant, p["merchant"]) and amount_matches(float(p["amount"]), amount, mcc or p["mcc"])):
            continue
        st = ag.request_state(store, deps, p["request_id"]) or {}
        dec, level = st.get("decision"), st.get("level") or "confirm"
        if dec == "approved":
            tok = st.get("approval_token")
            if tok and mod is not None and callable(getattr(mod, "verify", None)):
                v = mod.verify(store, deps, tok, st.get("cart_hash"), amount, merchant, consume=True)
                if not v.get("valid"):
                    continue
            store.x("UPDATE card_pending SET used_ts=? WHERE request_id=? AND used_ts IS NULL", (int(now), p["request_id"]))
            _record_tip(store, deps, card, st, amount - float(p["amount"]), p["request_id"])
            who = "Your family approved" if level == "family" else "You approved"
            return _answer(True, level, f"{who} this in Guardian.", p["request_id"], matched=True)
        if dec == "declined":
            store.x("UPDATE card_pending SET used_ts=? WHERE request_id=?", (int(now), p["request_id"]))
            return _answer(False, level, "This purchase was declined in Guardian.", p["request_id"], matched=True)
        return _answer(False, level, _wait_text(level, still=True), p["request_id"], pending=True, matched=True)
    return None


def _record_tip(store, deps: dict, card, state: dict, extra: float, request_id: str) -> None:
    """The approved request counts its own amount in the budget; a tip on top (restaurant tolerance) is counted here."""
    if extra < 0.005:
        return
    bm = ag.budget_mod(deps)
    fn = getattr(bm, "record_spend", None) if bm is not None else None
    if callable(fn):
        try:
            fn(store, card["member"], str(state.get("category") or "dining"), round(extra, 2), source="card",
               ref=request_id, household=card["household"])
        except Exception:  # noqa: BLE001 - budgeting is an extra on this path, never a reason to fail the charge
            log.exception("budget.record_spend failed for a card tip")


def _wait_text(level: str, still: bool = False) -> str:
    if level == "family":
        return ("Still waiting for your family to approve this in Guardian. Try again once they have." if still else
                "This needs a family member's OK. We've asked them in Guardian — try again once they approve.")
    return ("Still waiting for your OK. Approve it on your phone and try again." if still else
            "Approve it on your phone and try again.")


async def decide_authorization(store, deps: dict, card, auth: dict) -> dict:
    """The whole card decision. Rules only, inside ANSWER_BUDGET_S; logs every answer in card_auths."""
    t0 = time.monotonic()
    now = time.time()
    simulated = bool(auth.get("simulated"))
    if card is None:
        return _answer(False, "block", "This card is not known to Guardian.", simulated=simulated)
    m = auth.get("merchant") if isinstance(auth.get("merchant"), dict) else {}
    merchant = str(m.get("name") or "").strip()[:120]
    if not merchant:
        raise HTTPException(400, "merchant.name is required")
    mcc = _mcc(m.get("mcc"))
    country = (str(m.get("country") or "").strip().upper()[:3]) or None
    amount = _amount(auth.get("amount"))
    currency = (str(auth.get("currency") or "USD").strip().upper()[:3]) or "USD"
    txn_id = (str(auth.get("txn_id") or "").strip()[:80]) or None
    if txn_id:
        prev = store.q("SELECT * FROM card_auths WHERE card_id=? AND txn_id=? AND ts>=? ORDER BY id DESC LIMIT 1",
                       (card["id"], txn_id, int(now) - TXN_REPEAT_S))
        if prev:                                        # a processor retry of the same charge: same answer, no new request
            p = prev[0]
            return _answer(bool(p["approved"]), p["level"], p["reason"], p["request_id"], repeat=True, simulated=simulated)

    ans = None
    blocked = _controls_check(store, card, amount, merchant, mcc, now)
    if blocked:
        ans = _answer(False, "block", blocked)
    if ans is None:
        ans = _match_live(store, deps, card, amount, merchant, mcc, now)
    if ans is None:
        ans = await _fresh(store, deps, card, amount, currency, merchant, mcc, country, simulated, t0, now)
    ms = int((time.monotonic() - t0) * 1000)
    store.x("INSERT INTO card_auths(card_id,household,member,ts,txn_id,key_id,amount,currency,merchant,mcc,country,approved,"
            "decision,level,reason,request_id,matched,simulated,ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (card["id"], card["household"], card["member"], int(now), txn_id, auth.get("key_id"), amount, currency, merchant,
             mcc, country, int(ans["approved"]), ans["decision"], ans["level"], ans["reason"], ans.get("request_id"),
             int(bool(ans.get("matched"))), int(simulated), ms))
    ans["simulated"] = simulated
    ans.pop("matched", None)
    if simulated:
        ans["elapsed_ms"] = ms
    return ans


async def _fresh(store, deps, card, amount, currency, merchant, mcc, country, simulated, t0, now) -> dict:
    mod = ag.purchases_mod(deps)
    if mod is None or not callable(getattr(mod, "evaluate", None)):
        return _answer(False, "block", "Purchase approvals are not switched on in this Guardian yet, so cards are declined.")
    req = {"actor": {"kind": "card", "id": card["id"], "name": card["label"]}, "member": card["member"],
           "merchant": {"name": merchant, **({"mcc": mcc} if mcc else {}), **({"country": country} if country else {})},
           "amount": amount, "currency": currency, "channel": "card",
           **({"note": "simulated card tap (sandbox)", "simulated": True} if simulated else {})}
    left = max(0.05, ANSWER_BUDGET_S - (time.monotonic() - t0))
    try:
        d = dict(await asyncio.wait_for(call(mod.evaluate, store, deps, req), left))
    except asyncio.TimeoutError:
        log.warning("card authorize: purchases.evaluate exceeded %.0f ms", left * 1000)
        return _answer(False, "block", "Guardian could not check this in time. Please try again.")
    except Exception:  # noqa: BLE001 - fail closed, but calmly
        log.exception("card authorize: evaluate failed")
        return _answer(False, "block", "Guardian could not check this just now. Please try again.")
    level, dec, rid = str(d.get("level") or ""), d.get("decision"), d.get("request_id")
    reasons = list(d.get("reasons") or [])
    if dec == "approved":
        return _answer(True, level, reasons[0] if reasons else "Approved by Guardian.", rid)
    if dec == "pending":
        if rid:
            store.x("INSERT OR REPLACE INTO card_pending(request_id,card_id,member,merchant,mcc,amount,currency,created,expires) "
                    "VALUES(?,?,?,?,?,?,?,?,?)", (rid, card["id"], card["member"], merchant, mcc, amount, currency,
                                                  int(now), int(now) + PENDING_TTL_S))
        return _answer(False, level, _wait_text(level), rid, pending=True)
    return _answer(False, level or "block", (d.get("advice") or (reasons[0] if reasons else "Guardian declined this.")), rid)


def summary(store, household: str) -> dict:
    since = int(time.time()) - 7 * 86400
    c = store.q("SELECT COUNT(*) n, COALESCE(SUM(status='locked'),0) l FROM cards WHERE household=? AND status!='closed'",
                (household,))[0]
    a = store.q("SELECT COUNT(*) n, COALESCE(SUM(approved=0),0) d FROM card_auths WHERE household=? AND ts>=?",
                (household, since))[0]
    return {"cards": int(c["n"]), "locked": int(c["l"]), "authorizations_week": int(a["n"]), "declined_week": int(a["d"])}


def mount(r, deps: dict):
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    store.ensure(ag.SCHEMA)
    either = device_or_admin(device_auth, require_auth)
    from .people import caregiver_guard

    def _adapter() -> IssuerAdapter:
        return adapter_for(store, deps)

    async def _run(coro_fn, *a):
        try:
            return await coro_fn(*a)
        except NotImplementedError as exc:
            raise HTTPException(501, str(exc) or NOT_BUILT) from None

    def _mine(card_id: str, device: str | None):
        row = card_row(store, card_id)
        if not row or row["household"] != household_for(deps, device):
            raise HTTPException(404, "No such card")
        if device is not None and device not in (row["member"], row["created_by"]):
            raise HTTPException(403, "Only the card's owner, or whoever set it up, can use or change it")
        return row

    @r.post("/api/f/cards")
    async def cards_create(body: dict = Body(default={}), device: str = Depends(device_auth),
                           _cg=Depends(caregiver_guard(deps, "add_card"))):
        household = household_for(deps, device)
        member = str(body.get("member") or device)
        if household_for(deps, member) != household:
            raise HTTPException(400, "That person is not in this household")
        store.touch_device(device)
        card = await _run(_adapter().create_card, household, member, str(body.get("label") or ""), device)
        card["note"] = "A practice card: it has no real card number and no money moves. Try a tap to see Guardian decide."
        return card

    @r.get("/api/f/cards")
    async def cards_list(device: str | None = Depends(either)):
        household = household_for(deps, device)
        a = _adapter()
        if a.name != "sandbox":
            cards = await _run(a.list_cards, device)
        else:
            rows = store.q("SELECT * FROM cards WHERE household=? AND status!='closed' ORDER BY created", (household,))
            cards = [_public(x) for x in rows if device is None or device in (x["member"], x["created_by"])]
        return {"cards": cards, "adapter": a.name, "sandbox": a.name == "sandbox",
                "partner_configured": bool(partner_keys(deps))}

    @r.post("/api/f/cards/{card_id}/controls")
    async def cards_controls(card_id: str, body: dict = Body(...), device: str | None = Depends(either),
                             _cg=Depends(caregiver_guard(deps, "card_controls"))):
        _mine(card_id, device)
        controls = await _run(_adapter().set_controls, card_id, body)
        return {"id": card_id, "controls": controls, "locked": bool(controls.get("locked"))}

    @r.get("/api/f/cards/{card_id}/authorizations")
    async def cards_auths(card_id: str, device: str | None = Depends(either)):
        _mine(card_id, device)
        rows = store.q("SELECT ts, amount, currency, merchant, mcc, approved, decision, level, reason, request_id, simulated, ms "
                       "FROM card_auths WHERE card_id=? ORDER BY id DESC LIMIT 50", (card_id,))
        return {"authorizations": [{**dict(x), "approved": bool(x["approved"]), "simulated": bool(x["simulated"])} for x in rows]}

    @r.post("/api/f/cards/{card_id}/simulate")
    async def cards_simulate(card_id: str, body: dict = Body(...), device: str = Depends(device_auth)):
        row = _mine(card_id, device)
        if _adapter().name != "sandbox":
            raise HTTPException(501, "Try a tap works with the sandbox cards only.")
        auth = {"card_id": row["id"], "amount": body.get("amount"), "currency": body.get("currency") or "USD",
                "merchant": body.get("merchant") if isinstance(body.get("merchant"), dict) else {"name": str(body.get("merchant") or "")},
                "txn_id": "sim_" + secrets.token_hex(6), "simulated": True}
        return await _run(_adapter().authorize, auth)

    @r.post("/api/f/cards/authorize")
    async def cards_authorize(request: Request):
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(400, "Body too large")
        kid = verify_signed(store, partner_keys(deps), request.headers, raw, nonce_table="card_nonces",
                            unconfigured=UNCONFIGURED)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, "Body must be JSON") from None
        if not isinstance(body, dict) or not body.get("card_id"):
            raise HTTPException(400, "Body must be a JSON object with card_id, amount, merchant and txn_id")
        auth = {"card_id": str(body["card_id"]), "amount": body.get("amount"), "currency": body.get("currency") or "USD",
                "merchant": body.get("merchant") if isinstance(body.get("merchant"), dict) else {},
                "txn_id": body.get("txn_id"), "key_id": kid, "simulated": False}
        ans = await _run(_adapter().authorize, auth)
        ans.pop("elapsed_ms", None)
        return ans

    return {"routes": ["/api/f/cards", "/api/f/cards/{id}/controls", "/api/f/cards/{id}/authorizations",
                       "/api/f/cards/{id}/simulate", "/api/f/cards/authorize"]}
