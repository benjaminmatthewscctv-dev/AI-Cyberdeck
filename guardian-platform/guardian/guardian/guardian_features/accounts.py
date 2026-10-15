"""Account takeover / SIM swap (area 3).

A SIM swap is how a scammer takes over a phone number: the carrier moves it to their SIM, the
victim's phone loses service, and from then on the password-reset codes for email and the bank
arrive on the scammer's handset. The phone app watches for its own SIM changing or service
dropping while Wi-Fi is still up (so it is not just a dead spot), and reports it here.

What this module does:
  * records SIM events per device (state and carrier only; no numbers, no ICCID),
  * tells the trusted contact straight away on 'changed' or on 'lost_service' while on Wi-Fi,
  * keeps a five-item hardening checklist per person,
  * works out an account-health light: red when a SIM event happened in the last 7 days, or a
    watched email is in a known leak and the password has not been changed; amber when there are
    open checklist items; green otherwise.

Carrier fraud lines (the number on the back of your bill is best — use these when it is not to hand):
    AT&T 800-331-0500     Verizon 800-922-0204     T-Mobile 800-937-8997

TODO (not built, needs the mailbox connector): reset-email clustering — several "reset your
password" emails from different services within an hour is the clearest takeover signal there is.
It needs read access to the person's inbox, so it waits for the mailbox connector and its own
privacy review (only sender domain and subject class would be read; nothing stored).

Routes (bearer device token):
    POST /api/f/account/sim        {state: changed|lost_service|restored, carrier?, had_wifi?}
    GET  /api/f/account/health
    POST /api/f/account/checklist  {id, done}
"""
from __future__ import annotations

import json
import time

from fastapi import Body, Depends, HTTPException

from .common import call, household_for

SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, household TEXT NOT NULL, device TEXT NOT NULL, state TEXT NOT NULL,
    carrier TEXT, had_wifi INTEGER, alerted INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS account_checklist (
    device TEXT NOT NULL, item TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL,
    PRIMARY KEY (device, item));
"""

SIM_STATES = {"changed", "lost_service", "restored"}
RED_DAYS = 7

CARRIER_NUMBERS = {"AT&T": "800-331-0500", "Verizon": "800-922-0204", "T-Mobile": "800-937-8997"}
CARRIER_NOTE = "The number on the back of your bill is best. If it is not to hand, these are the carriers' own lines."

CHECKLIST = [
    {"id": "port_out_pin", "text": "Ask your carrier for a port-out (number transfer) PIN, so nobody can move your number."},
    {"id": "authenticator", "text": "Use an authenticator app for your email and bank instead of text-message codes."},
    {"id": "carrier_account_pin", "text": "Set an account PIN or passcode with your carrier for any changes."},
    {"id": "email_recovery", "text": "Check the recovery phone and email on your main email account are yours."},
    {"id": "breach_password_changed", "text": "Change the password on the account that showed up in a data leak."},
]
_IDS = {c["id"] for c in CHECKLIST}


def _whose_phone(store, device: str) -> str:
    """'Mom's phone' / 'Mom's phone' (label already says phone) / 'A family phone'."""
    r = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
    label = (r[0]["label"] or "").strip() if r else ""
    if not label:
        return "A family phone"
    return label if label.lower().endswith("phone") else f"{label}'s phone"


def sim_event(store, household: str, device: str, state: str, carrier: str | None, had_wifi: bool | None) -> dict:
    """Store the event; say whether it is one the family should hear about, and what to do."""
    if state not in SIM_STATES:
        raise HTTPException(400, "state must be changed, lost_service or restored")
    alert = state == "changed" or (state == "lost_service" and bool(had_wifi))
    now = int(time.time())
    store.x("INSERT INTO sim_events(household,device,state,carrier,had_wifi,alerted,ts) VALUES(?,?,?,?,?,?,?)",
            (household, device, state, (carrier or "")[:40] or None, None if had_wifi is None else int(had_wifi),
             int(alert), now))
    who = _whose_phone(store, device)
    if state == "changed":
        message = f"{who} SIM changed unexpectedly. If they did not do this, call the carrier now."
        advice = ("If you did not change your SIM yourself, call your carrier right now and say 'I think my "
                  "number was moved to another SIM'. Then change your email password from a computer.")
    elif state == "lost_service" and alert:
        message = f"{who} lost service unexpectedly. If they did not do this, call the carrier now."
        advice = ("Your phone has no signal but Wi-Fi works. That can be an outage, or your number being moved. "
                  "Call your carrier from another phone and ask whether your number is still on your SIM.")
    elif state == "lost_service":
        message, advice = "", "No signal right now. If it stays gone for more than a few minutes, call your carrier."
    else:
        message, advice = "", "Service is back. If you did not expect it to drop, mention it to your carrier."
    return {"alerted": alert, "message": message, "advice": advice, "carrier_numbers": dict(CARRIER_NUMBERS),
            "note": CARRIER_NOTE}


def set_checklist(store, device: str, item: str, done: bool) -> dict:
    if item not in _IDS:
        raise HTTPException(400, "Unknown checklist item")
    store.x("INSERT OR REPLACE INTO account_checklist(device,item,done,ts) VALUES(?,?,?,?)",
            (device, item, int(done), int(time.time())))
    return {"ok": True, "id": item, "done": done}


def _breaches(store, device: str) -> int:
    n = 0
    for r in store.q("SELECT known FROM breach_watch WHERE device=?", (device,)):
        try:
            n += len(json.loads(r["known"] or "[]"))
        except (TypeError, ValueError):
            continue
    return n


def health(store, device: str) -> dict:
    """{status, next_action, checklist, breaches, sim_event_days}"""
    now = int(time.time())
    done = {r["item"]: bool(r["done"]) for r in store.q("SELECT item, done FROM account_checklist WHERE device=?", (device,))}
    breaches = _breaches(store, device)
    sim = store.q("SELECT state, carrier, ts FROM sim_events WHERE device=? AND alerted=1 AND ts>=? ORDER BY ts DESC LIMIT 1",
                  (device, now - RED_DAYS * 86400))
    checklist = [{"id": c["id"], "text": c["text"], "done": done.get(c["id"], False),
                  "needed": c["id"] != "breach_password_changed" or breaches > 0} for c in CHECKLIST]
    open_items = [c for c in checklist if c["needed"] and not c["done"]]
    if sim:
        carrier = sim[0]["carrier"]
        num = CARRIER_NUMBERS.get(carrier or "", "")
        status = "red"
        next_action = (f"Call {carrier} at {num} and ask whether your number was moved to another SIM." if num else
                       "Call your carrier (the number on the back of your bill) and ask whether your number was moved to another SIM.")
    elif breaches and not done.get("breach_password_changed"):
        status = "red"
        next_action = "Your email was in a data leak. Change that account's password, then tick it off here."
    elif open_items:
        status = "amber"
        next_action = open_items[0]["text"]
    else:
        status = "green"
        next_action = "Nothing to do right now. Your accounts have the basic protections in place."
    return {"status": status, "next_action": next_action, "checklist": checklist, "breaches": breaches,
            "sim_event": {"state": sim[0]["state"], "ts": sim[0]["ts"]} if sim else None}


def summary(store, household: str) -> dict:
    """Family dashboard contribution: {"members": {device: {status, next_action}}}."""
    devices = {r["device"] for r in store.q("SELECT device FROM device_meta")}
    devices |= {r["device"] for r in store.q("SELECT DISTINCT device FROM sim_events WHERE household=?", (household,))}
    out = {}
    for d in sorted(devices):
        h = health(store, d)
        out[d] = {"status": h["status"], "next_action": h["next_action"]}
    return {"members": out}


def mount(r, deps: dict):
    store, notify, device_auth = deps["store"], deps["notify"], deps["device_auth"]
    store.ensure(SCHEMA)

    @r.post("/api/f/account/sim")
    async def sim(body: dict = Body(...), device: str = Depends(device_auth)):
        store.touch_device(device)
        res = sim_event(store, household_for(deps, device), device, str(body.get("state", "")),
                        body.get("carrier"), body.get("had_wifi"))
        if res["alerted"]:
            await call(notify, device, "sim_swap", res["message"], escalate=True)
        res.pop("message", None)
        return res

    @r.get("/api/f/account/health")
    async def account_health(device: str = Depends(device_auth)):
        return health(store, device)

    @r.post("/api/f/account/checklist")
    async def checklist(body: dict = Body(...), device: str = Depends(device_auth)):
        return set_checklist(store, device, str(body.get("id", "")), bool(body.get("done", True)))

    return {"routes": ["/api/f/account/sim", "/api/f/account/health", "/api/f/account/checklist"]}
