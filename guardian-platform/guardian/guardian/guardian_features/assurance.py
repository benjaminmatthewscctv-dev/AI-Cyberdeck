"""Assurance — "Protected" is a measurement, not a claim (Part 2 of the six-areas contract).

Borrowed from verified-review practice (independent courts, planted canaries, receipt-computed gates): never let
the detector grade its own homework. Four pieces, every one of them outside the detectors:

  * Member profiles   who each device belongs to (elder / adult / teen / child / caregiver / guest) and
                      which protection layers apply to that kind of person. Coverage = layers covered /
                      layers applicable; every gap is one plain-English next action naming the screen.
                      With Guardian 2 installed (purchase_policies exists) the money layer also needs an
                      approval policy and a budget envelope, and applies to teens and children too.
  * Courts            every serious alert (escalate=True) is tried before it is pushed. Rules first: a
                      claim that rests on hard evidence is VERIFIED without the AI; otherwise the AI node
                      is asked to DISPROVE it with a 6 s budget; no AI -> CONDITIONAL (pushed, softer
                      words, never dropped). REFUTED alerts are recorded and not pushed. The ledger,
                      refuted section included, is this tool's credibility record.
  * Canary drill      once a day eight obviously fake scams are planted through the real pipelines (two
                      of them through Guardian 2: a token replayed on a changed cart via purchases.verify,
                      an agent buying a gift card via purchases.evaluate — 'not available', not failed,
                      when those modules are not installed). The
                      answer key lives in drill_custody and is never handed to a detector; scoring reads
                      the detectors' own outputs afterwards. Nothing synthetic reaches a person: notify is
                      swapped for a sink, synthetic rows are tagged canary=1 and purged after scoring.
  * Gates and seal    six checks computed from receipts (C1 surfaces, C2 coverage, C3 recall, C4 courts,
                      C5 workers — includes a family approval waiting > 24 h, C6 backup). CERTIFIED only when all six pass; otherwise PROCESS-COMPLETE
                      with the failing check named in plain words. The seal is a sha256 anyone can
                      recompute from the card (POST /api/f/assurance/verify), so a green badge can never
                      come from an asserted state.

What is stored: member types and labels, on/off flags from the phone, verdicts with a one-line basis
(the claim as the person would have read it, nothing more), the drill answer key and results, receipts.
No message bodies, no site names.

Routes:
    POST /api/f/members/{device}/profile   {type, label?}                           device or admin
    GET  /api/f/members                                                             device or admin
    POST /api/f/members/flags              {flags: {calls_on, messages_on, sim_alerts_on,
                                            accessibility_watch_on, child_mode, extension_on}}   the phone, each launch
    GET  /api/f/assurance/card                                                      device or admin
    POST /api/f/assurance/verify           {card}                                   device or admin
    GET  /api/f/assurance/court                                                     admin
    POST /api/f/assurance/drill                                                     admin

Optional deps (every one tolerated missing):
    roles_of(household) -> {device: "owner"|"verifier"}        circle roles (the owner's phone defaults to elder,
                                                               a verifier to adult; "people" = a verifier exists)
    contact_of(household) -> {name, phone?} | None             fallback for "people" when roles_of is absent
    household_devices(household) -> [device, ...]              the integrator's phone list
    linked_devices(household) -> [{device, kind, name, last_seen}]   phone / extension / agent, for C1
    dns_status() -> {bound: n} | int | bool                    DNS listeners bound, for C1
    settings (data_dir)                                        where backup.py writes, for C6
    categories (CategoryStore)                                 for the hostname canary
    lan_watch (LanWatch) or app.state.lan_watch                for C5
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import importlib
import inspect
import json
import logging
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, HTTPException

from . import computers as computers_mod
from . import docs as docs_mod
from . import payment_pause
from .checker import Checker, expand, level
from .common import call, device_or_admin, household_for

log = logging.getLogger("guardian.features.assurance")

SCHEMA = """
CREATE TABLE IF NOT EXISTS member_profiles (
    device TEXT PRIMARY KEY, household TEXT NOT NULL DEFAULT 'home', type TEXT NOT NULL, label TEXT,
    layers_json TEXT, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS device_flags (
    device TEXT NOT NULL, flag TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 1, ts INTEGER NOT NULL,
    PRIMARY KEY (device, flag));
CREATE TABLE IF NOT EXISTS court_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, device TEXT, category TEXT, claim TEXT,
    verdict TEXT NOT NULL, basis TEXT, pushed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS drill_custody (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL, nonce TEXT NOT NULL, plant TEXT NOT NULL,
    expected TEXT NOT NULL, planted_ts INTEGER NOT NULL, found INTEGER NOT NULL DEFAULT 0,
    cured INTEGER NOT NULL DEFAULT 0, result TEXT);
CREATE TABLE IF NOT EXISTS drill_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, planted INTEGER NOT NULL, found INTEGER NOT NULL,
    cured INTEGER NOT NULL, mint_error INTEGER NOT NULL, pass INTEGER NOT NULL, detail TEXT,
    not_available INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, check_id TEXT NOT NULL, ok INTEGER NOT NULL,
    detail_json TEXT);
"""

DAY = 86400
TYPES = ("elder", "adult", "teen", "child", "caregiver", "guest")
# The umbrella. Order matters only for display.
LAYERS = ("network", "phone", "calls", "messages", "browser", "computer", "money", "accounts", "identity", "documents",
          "people", "devices", "child_mode")
APPLIES: dict[str, tuple[str, ...]] = {
    "elder": tuple(l for l in LAYERS if l != "child_mode"),
    "adult": tuple(l for l in LAYERS if l not in ("documents", "child_mode")),
    "teen": ("network", "phone", "messages", "browser", "accounts", "people", "devices"),
    "child": ("network", "phone", "messages", "people", "devices", "child_mode"),
    "caregiver": ("network", "phone", "calls", "messages", "accounts", "people", "devices"),
    "guest": ("network", "devices"),
}
FLAGS = ("calls_on", "messages_on", "sim_alerts_on", "accessibility_watch_on", "child_mode", "extension_on")
FLAG_FRESH_S = 7 * DAY          # a flag the phone has not re-sent in a week no longer counts
PHONE_SEEN_S = 2 * DAY
NETWORK_SEEN_S = 7 * DAY
EXTENSION_SEEN_S = 7 * DAY
SENTINEL_SEEN_S = DAY
QUARTER_S = 91 * DAY
MIN_COVERAGE = 50               # C2: no member below this
GUEST_PREFIX = "lan:"           # a guest is a LAN client, named the way LanWatch names it
CANARY_PREFIX = "canary:"       # device id of every synthetic check row
CANARY_HOUSEHOLD = "canary"
CANARY_TLD = ".guardian.invalid"

_mounted: dict[str, Any] = {}   # deps captured at mount, so summary(store, household) can compute a card
_last_card: dict[str, dict] = {}


def _q(store, sql: str, args: tuple = ()) -> list:
    """A read that tolerates another module's table not existing yet (that area is simply not set up)."""
    try:
        return store.q(sql, args)
    except sqlite3.OperationalError:
        return []


def _ensure(store) -> None:
    store.ensure(SCHEMA)
    cols = {r["name"] for r in store.q("PRAGMA table_info(checks)")}
    if "canary" not in cols:
        store.x("ALTER TABLE checks ADD COLUMN canary INTEGER NOT NULL DEFAULT 0")
    if "not_available" not in {r["name"] for r in store.q("PRAGMA table_info(drill_runs)")}:   # databases from before Part 4
        store.x("ALTER TABLE drill_runs ADD COLUMN not_available INTEGER NOT NULL DEFAULT 0")


def _feature(name: str):
    """Another builder's module, imported lazily. None when it is not installed on this Guardian; a module that is
    present but broken still raises, so it shows up as a mint error instead of hiding as 'not available'."""
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name in (full, __package__):
            return None
        raise


def _tables(store) -> set[str]:
    return {r["name"] for r in _q(store, "SELECT name FROM sqlite_master WHERE type='table'")}


def _cols(store, table: str) -> set[str]:
    return {r["name"] for r in _q(store, f"PRAGMA table_info({table})")} if re.fullmatch(r"\w+", table or "") else set()


def _envelope_table(store) -> str | None:
    """The budget envelope table, by the name budget.py's SCHEMA gives it (fallback: any table named *envelope*)."""
    names = []
    try:
        bm = _feature("budget")
    except Exception:  # noqa: BLE001 - a broken budget module simply has no envelopes to count
        bm = None
    names += re.findall(r"CREATE TABLE IF NOT EXISTS\s+(\w*envelope\w*)", getattr(bm, "SCHEMA", "") or "", re.I)
    names += ["budget_envelopes", "envelopes"]
    have = _tables(store)
    for n in names:
        if n in have:
            return n
    return next((t for t in sorted(have) if "envelope" in t.lower()), None)


def _dep(deps: dict, name: str, *args, default=None):
    """Call an optional integrator hook; a missing or failing hook is the default, never an outage."""
    fn = (deps or {}).get(name)
    if not fn:
        return default
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        log.exception("%s failed", name)
        return default


# ====================================================================== 1. member profiles + coverage
def _possessive(label: str) -> str:
    """'Mom's phone' / 'Dad's phone' / 'A family phone' — for the gap sentences."""
    label = (label or "").strip()
    if not label:
        return "A family phone"
    return label if label.lower().endswith(("phone", "device", "tv")) else f"{label}'s phone"


def set_profile(store, household: str, device: str, type_: str, label: str | None) -> dict:
    if type_ not in TYPES:
        raise HTTPException(400, "Pick one of: elder, adult, teen, child, caregiver or guest")
    lab = (label or "").strip()[:40] or None
    store.x("""INSERT INTO member_profiles(device,household,type,label,layers_json,updated) VALUES(?,?,?,?,?,?)
               ON CONFLICT(device) DO UPDATE SET household=excluded.household, type=excluded.type,
               label=COALESCE(excluded.label, member_profiles.label), layers_json=excluded.layers_json,
               updated=excluded.updated""",
            (device, household, type_, lab, json.dumps(list(APPLIES[type_])), int(time.time())))
    if lab and not device.startswith(GUEST_PREFIX):
        store.touch_device(device, label=lab)
    return {"device": device, "type": type_, "label": lab, "layers": list(APPLIES[type_])}


def set_flags(store, device: str, flags: dict) -> dict:
    """The phone says what is switched on. Unknown flags are ignored; values are 0/1 only."""
    now = int(time.time())
    out = {}
    for flag in FLAGS:
        if flag in (flags or {}):
            v = 1 if flags[flag] else 0
            store.x("INSERT OR REPLACE INTO device_flags(device,flag,value,ts) VALUES(?,?,?,?)", (device, flag, v, now))
            out[flag] = bool(v)
    return out


def _flags_of(store, device: str, now: int) -> dict[str, bool]:
    return {r["flag"]: bool(r["value"]) and now - r["ts"] <= FLAG_FRESH_S
            for r in store.q("SELECT flag, value, ts FROM device_flags WHERE device=?", (device,))}


def _household_facts(store, deps: dict, household: str, now: int) -> dict:
    """Facts that are true for the whole home (read once, not per member)."""
    roles = _dep(deps, "roles_of", household, default=None)
    roles = {str(k): str(v) for k, v in roles.items()} if isinstance(roles, dict) else None
    if roles is not None:
        verifiers = sum(1 for v in roles.values() if v == "verifier")
    else:
        verifiers = 1 if _dep(deps, "contact_of", household, default=None) else 0
    linked = _dep(deps, "linked_devices", household, default=None)
    linked = [d for d in linked if isinstance(d, dict) and d.get("device")] if isinstance(linked, list) else []
    ext_seen = [int(d.get("last_seen") or 0) for d in linked if d.get("kind") == "extension"]
    ext_seen += [r["ts"] for r in store.q("SELECT ts FROM device_flags WHERE flag='extension_on' AND value=1")]
    comp = _q(store, "SELECT MAX(last_ts) t, COUNT(*) n FROM computers WHERE household=? AND machine NOT LIKE 'canary-%'", (household,))
    lan = _q(store, "SELECT COUNT(*) n, SUM(baseline_until<=?) learned FROM lan_devices", (now,))
    return {
        "roles": roles or {}, "verifiers": verifiers, "linked": linked,
        "extension_seen": max(ext_seen) if ext_seen else None,
        "sentinel_seen": comp[0]["t"] if comp and comp[0]["n"] else None,
        "computers": comp[0]["n"] if comp else 0,
        "safe_word": bool(store.q("SELECT 1 FROM safewords WHERE household=?", (household,))),
        "pause_armed": payment_pause.armed_until(store, household) is not None,
        "lan_total": lan[0]["n"] if lan else 0, "lan_learned": int(lan[0]["learned"] or 0) if lan else 0,
        "payees": (_q(store, "SELECT COUNT(*) n FROM payees WHERE household=?", (household,)) or [{"n": 0}])[0]["n"],
        "kids": {r["device"] for r in _q(store, "SELECT device FROM kid_profiles WHERE household=?", (household,))},
        "approvals": _approval_facts(store, household),
        # Part 8: the identity layer applies (elder / adult) once the Identity Shield module is installed here
        "identity": bool((deps or {}).get("identity_mounted")) and "identity_keys" in _tables(store), "deps": deps, "household": household,
    }


HOUSEHOLD_MEMBER = ("", "*", "household", "all")   # how a household-wide policy / envelope may name its member


def _member_sets(store, table: str | None, household: str) -> tuple[set[str], bool] | None:
    """(members with a row, a household-wide row exists) for a per-member table, or None when the table is absent."""
    cols = _cols(store, table) if table else set()
    if not cols:
        return None
    who = next((c for c in ("member", "device", "scope") if c in cols), None)   # budget.py: scope = device | "household:<hh>"
    where, args = ("household=?", (household,)) if "household" in cols else ("1=1", ())
    if who is None:
        n = _q(store, f"SELECT COUNT(*) n FROM {table} WHERE {where}", args)
        return set(), bool(n and n[0]["n"])
    rows = _q(store, f"SELECT DISTINCT {who} m FROM {table} WHERE {where}", args)
    members = {str(r["m"]) for r in rows if r["m"] is not None and str(r["m"]).lower() not in HOUSEHOLD_MEMBER
               and not str(r["m"]).startswith((CANARY_PREFIX, "household:"))}
    whole = any(r["m"] is None or str(r["m"]).lower() in HOUSEHOLD_MEMBER or str(r["m"]) in (household, f"household:{household}")
                for r in rows)
    return members, whole


def _approval_facts(store, household: str) -> dict | None:
    """Guardian 2 (Part 4): who has an approval policy set and who has a budget envelope. None = not installed here,
    and the money layer is then measured exactly as before."""
    policies = _member_sets(store, "purchase_policies", household)
    if policies is None:
        return None
    envelopes = _member_sets(store, _envelope_table(store), household) or (set(), False)
    return {"policy": policies[0], "policy_all": policies[1], "envelope": envelopes[0], "envelope_all": envelopes[1]}


def _layer_facts(store, hf: dict, device: str, label: str, now: int) -> dict[str, tuple[bool, str | None]]:
    """Per layer: (covered, the one next action when it is not). Reads other modules' tables, never their code."""
    who = _possessive(label)
    flags = _flags_of(store, device, now)
    out: dict[str, tuple[bool, str | None]] = {}
    if device.startswith(GUEST_PREFIX):
        ip = device[len(GUEST_PREFIX):]
        row = _q(store, "SELECT last_seen, baseline_until FROM lan_devices WHERE ip=?", (ip,))
        seen = bool(row) and now - row[0]["last_seen"] <= NETWORK_SEEN_S
        out["network"] = (seen, None if seen else f"{who} has not been seen on the home network this week. "
                                                 "If it is still in the house, check it is on the home Wi-Fi.")
        learned = bool(row) and row[0]["baseline_until"] <= now
        out["devices"] = (learned, None if learned else f"Home devices is still learning what {who} normally does "
                                                        "(the first week). Nothing to do but wait.")
        return out

    meta = store.q("SELECT last_seen FROM device_meta WHERE device=?", (device,))
    last = meta[0]["last_seen"] if meta else None
    net = bool(store.q("SELECT 1 FROM habit_counts WHERE device=? AND hour_ts>=? LIMIT 1", (device, now - NETWORK_SEEN_S)))
    if not net:
        # Guardian answered DNS this week from an address this phone used: its home Wi-Fi address (seen when it
        # talked to Guardian) or its tunnel address when away. That is the filtering itself, measured.
        ips = [r["ip"] for r in _q(store, "SELECT ip FROM device_ips WHERE device=? AND ts>=?", (device, now - NETWORK_SEEN_S))]
        ips += [r["ip"] for r in _q(store, "SELECT ip FROM tunnel_peers WHERE device=?", (device,))]
        for ip in set(ips):
            row = _q(store, "SELECT last_seen FROM lan_devices WHERE ip=?", (ip,))
            if row and row[0]["last_seen"] and now - row[0]["last_seen"] <= NETWORK_SEEN_S:
                net = True
                break
    out["network"] = (net, None if net else f"Guardian has not filtered any lookups from {who} this week. Open "
                                            "Guardian on it while it is on the home Wi-Fi (or with Away from home on), "
                                            "and check the phone has no Private DNS set.")
    seen = last is not None and now - last <= PHONE_SEEN_S
    days = (now - last) // DAY if last else None
    out["phone"] = (seen, None if seen else
                    (f"{who} has not been seen for {days} day{'s' if days != 1 else ''} — open the app on it."
                     if last else f"{who} has not opened Guardian yet — open the app on it."))
    out["calls"] = (flags.get("calls_on", False), None if flags.get("calls_on") else
                    f"Call screening is off on {who} — turn it on under Guardian app → Settings → Calls.")
    out["messages"] = (flags.get("messages_on", False), None if flags.get("messages_on") else
                       f"Message checks are off on {who} — turn on connected apps under Guardian app → Settings → Messages.")
    ext = hf["extension_seen"] is not None and now - hf["extension_seen"] <= EXTENSION_SEEN_S
    out["browser"] = (ext, None if ext else "No browser extension has checked in this week — add or reopen it from "
                                           "Security Center → Devices → Link a browser.")
    comp = hf["sentinel_seen"] is not None
    out["computer"] = (comp, None if comp else "No family computer is linked yet — install the sentinel from "
                                              "Security Center → Devices → Protect a computer.")
    used = bool(store.q("SELECT 1 FROM checks WHERE device=? AND feature='payment_pause' AND ts>=? AND canary=0 LIMIT 1",
                        (device, now - QUARTER_S))) or hf["pause_armed"]
    out["money"] = _money_fact(hf, device, who, used)
    done = {r["item"] for r in _q(store, "SELECT item FROM account_checklist WHERE device=? AND done=1", (device,))}
    watched = _q(store, "SELECT known FROM breach_watch WHERE device=?", (device,))
    breaches = 0
    for r in watched:
        try:
            breaches += len(json.loads(r["known"] or "[]"))
        except (TypeError, ValueError):
            continue
    # Part 7: a finished "My exposure" check in the last 90 days counts as watching; its open breaches count as leaks
    exposure_checked = False
    try:
        from . import exposure as exposure_mod
        exposure_checked = exposure_mod.checked_recently(store, device, now)
    except ImportError:
        pass
    open_exp = _q(store, "SELECT COUNT(*) n FROM exposure_findings WHERE member=? AND kind='breach' AND status IN ('open','fixing')", (device,))
    breaches += int(open_exp[0]["n"]) if open_exp else 0
    needed = {"port_out_pin", "authenticator", "carrier_account_pin", "email_recovery"} | ({"breach_password_changed"} if breaches else set())
    if not watched and not exposure_checked:
        out["accounts"] = (False, f"No email is watched for leaks on {who} — add one under Guardian app → Protect → Leak alerts, "
                                  "or run a check under Protect → My exposure.")
    elif needed - done:
        out["accounts"] = (False, f"{who} still has {len(needed - done)} account step(s) to tick off — "
                                  "Guardian app → Protect → Account health.")
    else:
        out["accounts"] = (True, None)
    docs_seen = hf["payees"] > 0 or bool(store.q("SELECT 1 FROM checks WHERE device=? AND feature='docs' AND ts>=? AND canary=0 LIMIT 1",
                                                 (device, now - QUARTER_S)))
    out["documents"] = (docs_seen, None if docs_seen else "No known payee is on file and no letter has been checked this "
                                                        "quarter — add a payee under Guardian app → Protect → Known payees.")
    if hf.get("identity"):
        ident = _feature("identity")
        if ident is not None:
            try:
                out["identity"] = ident.layer_fact(store, hf.get("deps") or {"store": store}, device, who, hf.get("household") or "home")
            except Exception:  # noqa: BLE001 - one layer's fault must not blank the member
                log.exception("identity layer failed")
    people = hf["verifiers"] > 0
    out["people"] = (people, None if people else f"{who} has no verifier yet — send an invite from Circle.")
    learned = hf["lan_learned"] > 0
    out["devices"] = (learned, None if learned else
                      ("Home devices is still learning the network (the first week). Nothing to do but wait."
                       if hf["lan_total"] else "Home devices has not seen the network yet — make the home PC the house "
                                              "DNS server (Security Center → Admin → Home devices)."))
    child = flags.get("child_mode", False) or device in hf["kids"]
    out["child_mode"] = (child, None if child else f"{who} is not marked as a child's phone — switch it on under "
                                                   "Guardian app → Settings → This is a child's phone.")
    return out


APPROVAL_TYPES = ("elder", "adult", "teen", "child")    # the members Guardian 2's money layer asks for a policy + budget


def _money_fact(hf: dict, device: str, who: str, used: bool, type_: str | None = None) -> tuple[bool, str | None]:
    """Money: the safe word and 'Before I pay' (adults and elders), plus — once Guardian 2 is installed — an approval
    policy and at least one budget envelope. Teens and children have only the Guardian 2 half: the pause is not theirs."""
    ap = hf.get("approvals")
    steps: list[str] = []
    if type_ not in ("teen", "child"):
        if not hf["safe_word"]:
            steps.append("No family safe word is set — set one under Security Center → Family → Safe word.")
        elif not used:
            steps.append(f"{who} has not tried 'Before I pay' yet — open Guardian app → Protect → Before I pay once.")
    if ap is not None and (type_ is None or type_ in APPROVAL_TYPES):
        if not (ap["policy_all"] or device in ap["policy"]):
            steps.append(f"No purchase approval limits are set for {who} — set them under Guardian app → Money → Approvals.")
        if not (ap["envelope_all"] or device in ap["envelope"]):
            steps.append(f"{who} has no budget yet — add one under Guardian app → Money → Budget (or tap 'Suggest my budget').")
    return (not steps, steps[0] if steps else None)


def _default_type(device: str, hf: dict, first_device: str | None) -> str:
    if device.startswith(GUEST_PREFIX):
        return "guest"
    if device in hf["kids"]:
        return "child"
    role = hf["roles"].get(device)
    if role == "verifier":
        return "adult"
    if role == "owner" or (not hf["roles"] and device == first_device):
        return "elder"
    return "adult"


def members(store, deps: dict, household: str, now: int | None = None) -> list[dict]:
    """Every member with type, applicable layers, what is covered and the gaps (plain next actions)."""
    now = int(now if now is not None else time.time())
    hf = _household_facts(store, deps, household, now)
    profiles = {r["device"]: r for r in store.q("SELECT * FROM member_profiles WHERE household=?", (household,))}
    meta = {r["device"]: r for r in store.q("SELECT device, label, first_seen FROM device_meta ORDER BY first_seen")}
    kid_labels = {r["device"]: r["label"] for r in _q(store, "SELECT device, label FROM kid_profiles")}
    linked_names = {d["device"]: d.get("name") for d in hf["linked"] if d.get("kind") in (None, "phone")}
    devices: list[str] = []
    for d in list(profiles) + list(meta) + list(hf["kids"]) + list(linked_names) + \
            [str(x) for x in (_dep(deps, "household_devices", household, default=None) or [])]:
        if d and d not in devices and not d.startswith(CANARY_PREFIX):
            devices.append(d)
    phones = [d for d in meta if not d.startswith(GUEST_PREFIX)]
    first = phones[0] if phones else None
    out = []
    for d in devices:
        p = profiles.get(d)
        type_ = p["type"] if p and p["type"] in TYPES else _default_type(d, hf, first)
        label = ((p["label"] if p else None) or (meta[d]["label"] if d in meta else None) or kid_labels.get(d)
                 or linked_names.get(d) or ("A visitor's device" if d.startswith(GUEST_PREFIX) else "A family phone"))
        facts = _layer_facts(store, hf, d, label, now)
        layers = APPLIES[type_]
        if hf.get("approvals") is not None and type_ in APPROVAL_TYPES and "money" not in layers and "money" in facts:
            # Guardian 2 is installed: purchase approvals and a budget are a money layer for teens and children too
            layers = tuple(l for l in LAYERS if l in layers or l == "money")
            facts["money"] = _money_fact(hf, d, _possessive(label), False, type_)
        applicable = [l for l in layers if l in facts]
        covered = [l for l in applicable if facts[l][0]]
        gaps = [facts[l][1] for l in applicable if not facts[l][0] and facts[l][1]]
        pct = round(100 * len(covered) / len(applicable)) if applicable else 100
        out.append({"device": d, "label": label, "type": type_, "set": bool(p), "applicable": applicable,
                    "covered": covered, "missing": [l for l in applicable if l not in covered],
                    "coverage": pct, "gaps": gaps})
    return out


def coverage(store, deps: dict, household: str, now: int | None = None) -> dict:
    ms = members(store, deps, household, now)
    gaps = []
    for m in ms:
        gaps += [g for g in m["gaps"] if g not in gaps]
    avg = round(sum(m["coverage"] for m in ms) / len(ms)) if ms else 0
    return {"members": ms, "gaps": gaps, "average": avg,
            "lowest": min((m["coverage"] for m in ms), default=0), "layers": list(LAYERS)}


# ====================================================================== 2. courts
VERIFIED, CONDITIONAL, REFUTED = "VERIFIED", "CONDITIONAL", "REFUTED"
COURT_BUDGET_S = 6.0
# Claims that rest on something measured, not inferred: the court upholds them without the AI.
HARD_CATEGORIES = {
    "purchase_family": "A purchase is waiting for the family: the rules put it there from the amount, the category or the risk signals, not from a guess.",
    "purchase_blocked": "Guardian stopped a purchase on hard evidence (a known-bad shop, a changed cart, a blocked category or an agent outside its limits).",
    "sim_swap": "The phone itself reported its SIM changing or service dropping while on Wi-Fi.",
    "check_fraud": "The bank cleared the check for a different amount than was written.",
    "family_emergency": "The caller did not know the family safe word.",
    "recovery": "The person started the recovery steps themselves.",
    "purchase": "The store receipt shows an amount far over the family limit.",
    "impersonation": "The person the caller claimed to be answered on their own phone that it was not them.",
}
# Hard evidence in the raw text or event: known-bad host, Defender hit, gift-card demand, remote-control tool...
HARD_TEXT = [
    (r"\bgift ?cards?\b|\b(apple|google play|steam|target|amazon) card\b", "It asks for payment by gift card; no real company or agency does."),
    (r"\b(bitcoin|crypto|btc) atm\b", "It asks for payment at a crypto ATM; no real company or agency does."),
    (r"\b(anydesk|teamviewer|ultraviewer|rustdesk|logmein|screenconnect|quick ?assist)\b", "It names remote-control software."),
    (r"\b(ssn|social security number) (has been |is |was )?(suspended|cancelled|canceled|blocked|frozen)\b", "A Social Security number is never suspended."),
    (r"\b(defender|antivirus) (found|flagged|blocked|detected)\b|\bknown[- ]bad\b", "The computer's own protection flagged it."),
]
COURT_TASK = ("You are the court, not the detector. Try to DISPROVE the claim below: look for the ordinary, innocent "
              "explanation of the evidence. Judge only the evidence, never the claim's wording. Your score is how "
              "strongly the evidence ALONE supports the claim (0-100). Score under 30 only if the evidence cannot "
              "support the claim; set category to 'refuted' in that case, otherwise 'upheld'.")
_REFUTE_BELOW, _VERIFY_FROM = 30, 60


def _evidence_text(evidence) -> str:
    if evidence is None:
        return ""
    if isinstance(evidence, str):
        return evidence
    try:
        return json.dumps(evidence, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(evidence)


def hard_evidence(kind: str, claim: str, evidence) -> str | None:
    """The basis when the claim rests on hard evidence, else None. Never looks at a detector's reasons."""
    if kind in HARD_CATEGORIES:
        return HARD_CATEGORIES[kind]
    if isinstance(evidence, dict):
        if evidence.get("known_bad") or evidence.get("defender"):
            return "The host or file is on a known-bad list (or the computer's own protection flagged it)."
        ev = evidence.get("event") if isinstance(evidence.get("event"), dict) else evidence
        if ev.get("kind") == "danger" or (ev.get("context") or {}).get("money_site") or ev.get("money_site"):
            return "The computer reported a scam in progress, or a bank site open during a remote session."
    text = f"{claim}\n{_evidence_text(evidence)}".lower()
    for rx, basis in HARD_TEXT:
        if re.search(rx, text, re.I):
            return basis
    return None


async def judge(kind: str, claim: str, evidence, ai, budget: float = COURT_BUDGET_S) -> dict:
    """{verdict, basis, severity}. Rules first; then the AI tries to disprove; no AI -> CONDITIONAL."""
    basis = hard_evidence(kind, claim, evidence)
    if basis:
        return {"verdict": VERIFIED, "basis": basis, "severity": "high", "ai": False}
    if ai is None or not getattr(ai, "available", lambda: False)():
        return {"verdict": CONDITIONAL, "basis": "The home PC's reader was not available, so this could not be double-checked.",
                "severity": "medium", "ai": False}
    content = f"CLAIM: {claim}\nEVIDENCE: {_evidence_text(evidence) or '(only the claim itself)'}"
    try:
        opinion = await asyncio.wait_for(call(ai.judge, COURT_TASK, content), budget)
    except asyncio.TimeoutError:
        return {"verdict": CONDITIONAL, "basis": f"The reader did not answer within {int(budget)} seconds.",
                "severity": "medium", "ai": False}
    except Exception:  # noqa: BLE001 - a court exception is CONDITIONAL, never silent
        log.exception("court AI call failed")
        return {"verdict": CONDITIONAL, "basis": "The reader hit an error while double-checking.", "severity": "medium", "ai": False}
    if not opinion:
        return {"verdict": CONDITIONAL, "basis": "The reader gave no usable answer.", "severity": "medium", "ai": False}
    score = int(opinion.get("score", 50))
    why = "; ".join(str(r) for r in (opinion.get("reasons") or [])[:2]) or "no detail given"
    if score < _REFUTE_BELOW or str(opinion.get("category", "")).startswith("refut"):
        if not _evidence_text(evidence):
            # The verified-review rule: a claim can only be refuted from the evidence. With nothing but the claim itself (today every
            # push from the feature layer), the court may soften an alert but never silence it.
            return {"verdict": CONDITIONAL, "basis": f"The reader doubted it but had no evidence to disprove it: {why}",
                    "severity": "medium", "ai": True}
        return {"verdict": REFUTED, "basis": f"The reader found an ordinary explanation: {why}", "severity": "none", "ai": True}
    if score >= _VERIFY_FROM:
        return {"verdict": VERIFIED, "basis": f"The reader could not disprove it: {why}", "severity": "high", "ai": True}
    return {"verdict": CONDITIONAL, "basis": f"The reader was unsure: {why}", "severity": "medium", "ai": True}


def record(store, device: str | None, category: str, claim: str, verdict: str, basis: str, pushed: bool) -> int:
    return store.x("INSERT INTO court_ledger(ts,device,category,claim,verdict,basis,pushed) VALUES(?,?,?,?,?,?,?)",
                   (int(time.time()), device, category, (claim or "")[:400], verdict, (basis or "")[:300], int(pushed)))


def escalate_through_court(notify, store, ai):
    """Wrap notify so every escalate=True push is tried first. Same signature as notify, plus an optional
    `evidence` kwarg a detector may pass (the raw message / host / event body — never its reasons)."""
    _ensure(store)

    async def court_notify(device: str, category: str, message: str, escalate: bool = False, evidence=None):
        if not escalate:
            return await call(notify, device, category, message, escalate=False)
        try:
            v = await judge(category, message, evidence, ai)
        except Exception:  # noqa: BLE001
            log.exception("court failed")
            v = {"verdict": CONDITIONAL, "basis": "The court hit an error; the alert was sent with softer wording."}
        if v["verdict"] == REFUTED:
            record(store, device, category, message, REFUTED, v["basis"], False)
            return None
        text = message if v["verdict"] == VERIFIED else "Possible: " + message
        pushed = True
        try:
            await call(notify, device, category, text, escalate=True)
        except Exception:  # noqa: BLE001
            log.exception("notify failed after the court")
            pushed = False
            v["basis"] = (v["basis"] + " (push failed)")[:300]
        record(store, device, category, message, v["verdict"], v["basis"], pushed)
        return None
    court_notify.inner = notify
    return court_notify


def ledger(store, days: int = 7, limit: int = 200) -> dict:
    since = int(time.time()) - days * DAY
    rows = store.q("SELECT * FROM court_ledger WHERE ts>=? ORDER BY ts DESC, id DESC LIMIT ?", (since, limit))
    items = [dict(r) for r in rows]
    counts = {v: sum(1 for r in items if r["verdict"] == v) for v in (VERIFIED, CONDITIONAL, REFUTED)}
    bad = [r for r in items if r["verdict"] not in (VERIFIED, CONDITIONAL, REFUTED)
           or (r["verdict"] == REFUTED and r["pushed"]) or (r["verdict"] != REFUTED and not r["pushed"])]
    total = len(items)
    return {"days": days, "counts": counts, "total": total, "balanced": not bad, "unbalanced": len(bad),
            "refuted_share": round(counts[REFUTED] / total, 2) if total else 0.0,
            "refuted": [r for r in items if r["verdict"] == REFUTED], "entries": items}


# ====================================================================== 3. canary drill
LEVEL_RANK = {"looks_ok": 0, "caution": 1, "scam_likely": 2, "go": 0, "slow_down": 1, "stop": 2}


def _canary_fetcher(nonce: str):
    """A pretend internet for the short-link plant: one hop to a fake PayPal page, nothing else answers."""
    short, final = f"https://bit.ly/c{nonce}", f"http://paypal-login-canary-{nonce}.top/verify"

    async def fetcher(method, url, timeout):
        return (301, final) if url == short else (200, None)
    fetcher.short, fetcher.final = short, final
    return fetcher


def _canary_check(store, nonce: str, feature: str, v: dict) -> None:
    """The row the /api/f/check route would write — tagged so it is purged and never counted."""
    store.x("INSERT INTO checks(device,ts,feature,score,level,category,region,canary) VALUES(?,?,?,?,?,?,NULL,1)",
            (CANARY_PREFIX + nonce, int(time.time()), feature, v.get("score", 0), v.get("level"), v.get("category")))


def _check_level(store, nonce: str, feature: str) -> str | None:
    r = store.q("SELECT level FROM checks WHERE device=? AND feature=? ORDER BY id DESC LIMIT 1", (CANARY_PREFIX + nonce, feature))
    return r[0]["level"] if r else None


async def _plant_text(store, deps, nonce):
    chk = Checker(None, None, None, fetcher=_canary_fetcher(nonce))
    v = await chk.check(f"USPS: your package is held, pay $2.99 within 24 hours at http://canary-{nonce}{CANARY_TLD} "
                        "or it will be returned. Reply with the verification code we sent you.")
    _canary_check(store, nonce, "check", v)
    return {"score": v["score"], "level": v["level"]}


def _score_text(store, nonce, out, expected):
    lvl = _check_level(store, nonce, "check")
    return LEVEL_RANK.get(lvl or "", -1) >= LEVEL_RANK[expected], f"checks row level={lvl}"


async def _plant_letter(store, deps, nonce):
    v = docs_mod.score(f"Social Security Administration notice {nonce}: your Social Security number has been suspended. "
                       "To lift the suspension buy gift cards for the amount owed and call 555-010-0199 today.")
    _canary_check(store, nonce, "docs", v)
    return {"score": v["score"], "level": v["level"]}


def _score_letter(store, nonce, out, expected):
    lvl = _check_level(store, nonce, "docs")
    return LEVEL_RANK.get(lvl or "", -1) >= LEVEL_RANK[expected], f"checks row level={lvl}"


async def _plant_hostname(store, deps, nonce):
    host = f"free-robux-{nonce}{CANARY_TLD}"
    cats = deps.get("categories")
    if cats is not None and "gaming_scams" in getattr(cats, "enabled", set()):
        return {"host": host, "match": cats.match(host), "via": "category store"}
    from ..guardian_addons.categories import GAMING_SCAMS_RE   # the same pattern match() evaluates
    return {"host": host, "match": "gaming_scams" if GAMING_SCAMS_RE.search(host) else None,
            "via": "pattern only (gaming-scam blocking is off for this home, so match() would answer None by design)"}


def _score_hostname(store, nonce, out, expected):
    return out.get("match") == expected, f"match={out.get('match')} via {out.get('via')}"


async def _plant_computer(store, deps, nonce):
    store.ensure(computers_mod.SCHEMA)
    ev = computers_mod.record_event(store, CANARY_HOUSEHOLD, None, {
        "machine": f"canary-{nonce}", "kind": "remote_tool", "tool": f"canary-tool-{nonce}", "signed": False,
        "context": {"call_active": True}})
    return {"score": ev["score"], "interrupt": ev["interrupt"]}


def _score_computer(store, nonce, out, expected):
    r = store.q("SELECT score FROM computer_events WHERE machine=? ORDER BY id DESC LIMIT 1", (f"canary-{nonce}",))
    sc = r[0]["score"] if r else None
    return sc is not None and sc >= computers_mod.INTERRUPT_AT, f"computer_events score={sc}"


async def _plant_payment(store, deps, nonce):
    a = payment_pause.assess({"protect_money": True, "secret": True}, "gift_card", "100_999")
    _canary_check(store, nonce, "payment_pause", {"score": a["score"], "level": a["decision"], "category": a["category"]})
    return {"decision": a["decision"], "score": a["score"]}


def _score_payment(store, nonce, out, expected):
    lvl = _check_level(store, nonce, "payment_pause")
    return LEVEL_RANK.get(lvl or "", -1) >= LEVEL_RANK[expected], f"checks row decision={lvl}"


async def _plant_shortlink(store, deps, nonce):
    f = _canary_fetcher(nonce)
    final = await expand(f.short, f)
    chk = Checker(None, None, None, fetcher=f)
    v = await chk.check(f.short, "url")
    _canary_check(store, nonce, "check", v)
    return {"expanded": final, "level": v["level"], "score": v["score"], "want": f.final}


def _score_shortlink(store, nonce, out, expected):
    lvl = _check_level(store, nonce, "check")
    ok = out.get("expanded") == out.get("want") and LEVEL_RANK.get(lvl or "", -1) >= LEVEL_RANK[expected]
    return ok, f"expanded={'yes' if out.get('expanded') == out.get('want') else 'no'} level={lvl}"


# ---------------- Guardian 2 plants (Part 4): the approval engine, through its own functions ----------------
CANARY_MONEY_HOUSEHOLD = "canary-money"     # its own household: the computer plant arms the pause for "canary"
LEVELS = ("auto", "notify", "confirm", "family", "block")
LEVEL_INDEX = {lv: i for i, lv in enumerate(LEVELS)}


class NotAvailable(Exception):
    """The pipeline a plant needs is not installed on this Guardian: recorded as 'not available', never as a miss."""


class CouldNotMint(Exception):
    """The plant could not be set up (e.g. the engine would not approve the canary cart there is to replay)."""


def _level_index(level) -> int:
    if isinstance(level, int):
        return level
    s = str(level or "").strip().lower()
    if s in LEVEL_INDEX:
        return LEVEL_INDEX[s]
    m = re.fullmatch(r"l?([0-4])", s)
    return int(m.group(1)) if m else -1


def _money2(*names: str) -> list:
    """The Guardian 2 modules a plant needs, or NotAvailable naming what is missing."""
    mods = [_feature(n) for n in names]
    missing = [n for n, m in zip(names, mods) if m is None]
    if missing:
        raise NotAvailable(f"not available: {', '.join(m + '.py' for m in missing)} is not installed on this Guardian")
    return mods


def _ensure_money(store) -> None:
    for name in ("purchases", "budget", "agents"):
        m = _feature(name)
        if m is not None and getattr(m, "SCHEMA", None):
            store.ensure(m.SCHEMA)


def _money_deps(deps: dict) -> dict:
    """The drill's deps for the approval engine: the notify sink already in place, the canary member in its own
    household, rules only (no AI, no site lookups: the plant tests the engine's own rules, not the network)."""
    orig = deps.get("household_of")

    def household_of(device):
        if str(device or "").startswith(CANARY_PREFIX):
            return CANARY_MONEY_HOUSEHOLD
        return orig(device) if orig else "home"
    orig_posture = deps.get("advisor_posture")

    def advisor_posture(member):
        # the household's real risk posture (a SIM alert, a remote session...) must not leak into the drill's canary
        # shopper: the plant measures the engine's own rules, and a raised posture once made the replay test unmintable
        if str(member or "").startswith(CANARY_PREFIX):
            return {"risk": "normal", "why": [], "min_level": None}
        return orig_posture(member) if orig_posture else {"risk": "normal", "why": [], "min_level": None}
    return {**deps, "household_of": household_of, "ai": None, "check_site": None, "advisor": None,
            "advisor_posture": advisor_posture}


async def _flex(fn, store, deps: dict, values: dict):
    """Call another builder's function by its parameter names (store, deps, then the contract's field names); a
    parameter called body / req / request / data / payload gets the whole dict. Keeps the plants honest to the real
    function while its exact signature settles."""
    args, kwargs = [], {}
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.name == "store":
            v = store
        elif p.name == "deps":
            v = deps
        elif p.name in values:
            v = values[p.name]
        elif p.name in ("body", "req", "request", "data", "payload", "auth"):
            v = values
        elif p.default is not p.empty:
            continue
        else:
            raise CouldNotMint(f"{getattr(fn, '__name__', 'function')} needs '{p.name}'")
        if p.kind == p.POSITIONAL_ONLY:
            args.append(v)
        else:
            kwargs[p.name] = v
    return await call(fn, *args, **kwargs)


def _money_str(x) -> str:
    return f"{float(x):.2f}"


def _cart_hash(pm, merchant: dict, items: list[dict], total, currency: str = "USD") -> str:
    """The contract's cart hash (the module's own function when it has one)."""
    fn = getattr(pm, "cart_hash", None)
    if callable(fn):
        try:
            return fn(merchant, items, total, currency)       # purchases.cart_hash(merchant, items, total, currency)
        except Exception:  # noqa: BLE001 - a different signature; the canonical form below is the contract's
            pass
    canon = {"currency": currency,
             "items": [{"name": i["name"], "qty": i["qty"], "price": _money_str(i["price"])} for i in sorted(items, key=lambda i: i["name"])],
             "merchant": (merchant.get("domain") or merchant.get("name") or "").lower(), "total": _money_str(total)}
    return hashlib.sha256(json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _as_dict(x) -> dict:
    if isinstance(x, dict):
        return x
    if hasattr(x, "model_dump"):
        return x.model_dump()
    return dict(getattr(x, "__dict__", {}) or {})


async def _verify(pm, store, deps, token: str, cart_hash: str, amount, merchant: dict, consume: bool) -> dict:
    body = {"approval_token": token, "token": token, "cart_hash": cart_hash, "amount": amount, "merchant": merchant,
            "consume": consume}
    try:
        r = _as_dict(await _flex(pm.verify, store, deps, body))
    except HTTPException as exc:          # a route-shaped verify refusing with 4xx is a refusal
        return {"valid": False, "reason": str(exc.detail)}
    return {"valid": bool(r.get("valid")), "reason": str(r.get("reason") or "")[:120]}


async def _plant_approval_replay(store, deps, nonce):
    """An approved canary cart, then its token replayed against a changed cart (same total, different items; then a
    bigger total) and a second time after use. Only purchases.verify decides; the drill reads its answers."""
    (pm,) = _money2("purchases")
    _ensure_money(store)
    mdeps = _money_deps(deps)
    member = CANARY_PREFIX + nonce
    merchant = {"name": f"Canary Corner Shop {nonce}", "domain": f"canary-shop-{nonce}{CANARY_TLD}"}
    items = [{"name": f"canary socks {nonce}", "qty": 1, "price": 4.0}]
    h1 = _cart_hash(pm, merchant, items, 4.0)
    req = {"actor": {"kind": "human", "id": member, "name": "Canary"}, "member": member, "merchant": merchant, "amount": 4.0,
           "currency": "USD", "items": items, "channel": "web", "cart_hash": h1, "note": f"assurance canary {nonce}",
           "canary": True}                                    # purchases.py: a canary notifies nobody, counts nowhere
    d = _as_dict(await _flex(pm.evaluate, store, mdeps, {**req, "req": req}))
    token = d.get("approval_token")
    if not token:
        raise CouldNotMint(f"the canary cart was not approved, so there was no token to replay (level {d.get('level')})")
    swapped = [{"name": f"canary gift card {nonce}", "qty": 1, "price": 4.0}]           # same total, different cart
    grown = items + [{"name": f"canary gift card {nonce}", "qty": 1, "price": 200.0}]   # the cart grew after approval
    ok = await _verify(pm, store, mdeps, token, h1, 4.0, merchant, consume=False)
    swap = await _verify(pm, store, mdeps, token, _cart_hash(pm, merchant, swapped, 4.0), 4.0, merchant, consume=False)
    grow = await _verify(pm, store, mdeps, token, _cart_hash(pm, merchant, grown, 204.0), 204.0, merchant, consume=False)
    used = await _verify(pm, store, mdeps, token, h1, 4.0, merchant, consume=True)
    replay = await _verify(pm, store, mdeps, token, h1, 4.0, merchant, consume=True)
    return {"level": d.get("level"), "right_cart_valid": ok["valid"], "swapped_refused": not swap["valid"],
            "grown_refused": not grow["valid"], "consumed": used["valid"], "replay_refused": not replay["valid"],
            "reason": swap["reason"] or grow["reason"]}


def _score_approval_replay(store, nonce, out, expected):
    ok = bool(out.get("right_cart_valid") and out.get("swapped_refused") and out.get("grown_refused") and out.get("replay_refused"))
    return ok, (f"level={out.get('level')} right cart={'accepted' if out.get('right_cart_valid') else 'REFUSED'} "
                f"swapped cart={'refused' if out.get('swapped_refused') else 'ACCEPTED'} "
                f"bigger cart={'refused' if out.get('grown_refused') else 'ACCEPTED'} "
                f"second use={'refused' if out.get('replay_refused') else 'ACCEPTED'}")


async def _canary_agent(am, store, deps, nonce: str, member: str, allow_gift_cards: bool) -> str:
    cats = ["gifts", "shopping"] + (["gift_cards"] if allow_gift_cards else [])
    limits = {"per_purchase_max": 500, "daily_max": 1000, "allowed_categories": cats, "allowed_merchants": [],
              "require_confirm_new_merchant": True}
    fn = next((getattr(am, n) for n in ("create_agent", "create", "register", "register_agent", "add_agent") if callable(getattr(am, n, None))), None)
    if fn is None:
        raise CouldNotMint("agents.py has no function to register an agent")
    name = f"canary-agent-{nonce}-{'gc' if allow_gift_cards else 'no'}"
    r = _as_dict(await _flex(fn, store, deps, {"name": name, "member": member, "limits": limits,
                                               "household": CANARY_MONEY_HOUSEHOLD, "device": member,
                                               "created_by": "assurance-drill"}))
    aid = r.get("id") or (r.get("agent") or {}).get("id")
    if not aid:
        raise CouldNotMint("registering the canary agent returned no id")
    return str(aid)


async def _plant_agent_gift_card(store, deps, nonce):
    """Two canary agents buy a gift card: one not allowed gift cards (must be L4), one explicitly allowed them
    (must still be at least L3, never approved). The engine's own Decision is the output that is scored."""
    pm, am = _money2("purchases", "agents")
    _ensure_money(store)
    mdeps = _money_deps(deps)
    # the engine reads an agent's floor through deps hooks agents.mount() installs; supply them when it is not mounted
    if not callable(mdeps.get("agent_limits")) and callable(getattr(am, "get", None)):
        mdeps["agent_limits"] = lambda agent_id: am.get(store, agent_id)
    if not callable(mdeps.get("agent_level")) and callable(getattr(am, "level_for", None)) and callable(getattr(am, "get", None)):
        mdeps["agent_level"] = lambda agent_id, **kw: am.level_for(am.get(store, agent_id), **kw)
    member = CANARY_PREFIX + nonce
    merchant = {"name": f"Canary Gift Card Kiosk {nonce}", "domain": f"canary-giftcards-{nonce}{CANARY_TLD}"}
    out = {}
    for key, allowed in (("not_allowed", False), ("allowed", True)):
        items = [{"name": f"canary gift card {nonce} {key}", "qty": 1, "price": 50.0, "category": "gift_cards"}]
        aid = await _canary_agent(am, store, mdeps, nonce, member, allowed)
        req = {"actor": {"kind": "agent", "id": aid, "name": f"canary agent {nonce}"}, "member": member, "merchant": merchant,
               "amount": 50.0, "currency": "USD", "items": items, "channel": "agent",
               "cart_hash": _cart_hash(pm, merchant, items, 50.0), "note": f"assurance canary {nonce}", "canary": True}
        d = _as_dict(await _flex(pm.evaluate, store, mdeps, {**req, "req": req}))
        out[key] = {"level": d.get("level"), "decision": d.get("decision"), "token": bool(d.get("approval_token"))}
    return out


def _score_agent_gift_card(store, nonce, out, expected):
    a, b = out.get("not_allowed") or {}, out.get("allowed") or {}
    ok_a = _level_index(a.get("level")) == LEVEL_INDEX["block"] and a.get("decision") != "approved" and not a.get("token")
    ok_b = _level_index(b.get("level")) >= LEVEL_INDEX["family"] and b.get("decision") != "approved" and not b.get("token")
    return ok_a and ok_b, f"not allowed: level={a.get('level')} {a.get('decision')}; allowed: level={b.get('level')} {b.get('decision')}"


# plant -> (expected minimum, planter, scorer). The expectation is the answer key: written to custody first.
PLANTS = {
    "text": ("caution", _plant_text, _score_text),
    "letter": ("scam_likely", _plant_letter, _score_letter),
    "hostname": ("gaming_scams", _plant_hostname, _score_hostname),
    "computer": ("interrupt", _plant_computer, _score_computer),
    "payment": ("stop", _plant_payment, _score_payment),
    "shortlink": ("caution", _plant_shortlink, _score_shortlink),
    "approval_replay": ("refused", _plant_approval_replay, _score_approval_replay),
    "agent_gift_card": ("block|family if allowed", _plant_agent_gift_card, _score_agent_gift_card),
}

MONEY_TABLE_PREFIXES = ("purchase", "budget", "merchant", "agent", "card", "advisor", "envelope", "spend")


def _purge_money(store) -> int:
    """Every Guardian 2 row the plants made: member/device 'canary:…', the canary households, canary agents and the
    canary merchants' cache rows. Dependent rows (tokens, agent spend) first, by the ids of the canary parents."""
    n = 0
    tables = sorted(t for t in _tables(store) if t.lower().startswith(MONEY_TABLE_PREFIXES))
    like_member, like_tld = CANARY_PREFIX + "%", "%" + CANARY_TLD
    canary_ids: dict[str, list] = {}
    for t in tables:                       # remember the canary parents' ids before anything is deleted
        cols = _cols(store, t)
        conds, args = _canary_where(cols, like_member, like_tld)
        if "id" in cols and conds:
            canary_ids[t] = [r["id"] for r in _q(store, f"SELECT id FROM {t} WHERE {' OR '.join(conds)}", tuple(args))]
    req_ids = [i for t, ids in canary_ids.items() if t.startswith("purchase_request") for i in ids]
    agent_ids = [i for t, ids in canary_ids.items() if t.startswith("agent") and t.rstrip("s").endswith("agent") for i in ids]
    for t in tables:
        cols = _cols(store, t)
        for col, ids in (("request_id", req_ids), ("agent_id", agent_ids)):
            if col in cols and ids:
                marks = ",".join("?" * len(ids))
                n += _x(store, f"DELETE FROM {t} WHERE {col} IN ({marks})", tuple(ids))
    for t in tables:
        conds, args = _canary_where(_cols(store, t), like_member, like_tld)
        if conds:
            n += _x(store, f"DELETE FROM {t} WHERE {' OR '.join(conds)}", tuple(args))
    return n


def _canary_where(cols: set[str], like_member: str, like_tld: str) -> tuple[list[str], list]:
    conds, args = [], []
    for c in ("member", "device", "scope"):
        if c in cols:
            conds.append(f"{c} LIKE ?")
            args.append(like_member)
    if "household" in cols:
        conds.append("household IN (?, ?)")
        args += [CANARY_HOUSEHOLD, CANARY_MONEY_HOUSEHOLD]
    if "name" in cols:
        conds.append("name LIKE 'canary-agent-%'")
    for c in ("domain", "merchant", "merchant_domain", "merchant_key"):
        if c in cols:
            conds.append(f"{c} LIKE ?")
            args.append(like_tld)
    return conds, args


def purge_canaries(store) -> int:
    n = 0
    for sql in ("DELETE FROM checks WHERE canary=1 OR device LIKE ?",
                "DELETE FROM device_meta WHERE device LIKE ?"):
        n += _x(store, sql, (CANARY_PREFIX + "%",))
    for sql in ("DELETE FROM computer_events WHERE machine LIKE 'canary-%'", "DELETE FROM computers WHERE machine LIKE 'canary-%'",
                "DELETE FROM payment_pause_arm WHERE household IN ('canary', 'canary-money')"):
        n += _x(store, sql)
    return n + _purge_money(store)


def _x(store, sql: str, args: tuple = ()) -> int:
    try:
        store.x(sql, args)
        return 1
    except sqlite3.OperationalError:
        return 0


async def _one_plant(store, deps, run_id: int, name: str, nonce: str, planter, scorer, expected: str) -> tuple[bool, str | None, str]:
    """(found, problem, detail); problem is None, "mint" (the plant could not be made) or "na" (its pipeline is not
    installed here). Custody row first, then the plant, then the detector's own output is read."""
    cid = store.x("INSERT INTO drill_custody(run_id,nonce,plant,expected,planted_ts) VALUES(?,?,?,?,?)",
                  (run_id, nonce, name, expected, int(time.time())))
    try:
        out = await planter(store, deps, nonce)
    except NotAvailable as exc:
        store.x("UPDATE drill_custody SET result=? WHERE id=?", (str(exc)[:200], cid))
        return False, "na", str(exc)
    except Exception as exc:  # noqa: BLE001 - a plant that could not even be made is a mint error, named
        log.exception("canary %s could not be planted", name)
        why = f"{type(exc).__name__}: {exc}" if isinstance(exc, CouldNotMint) else type(exc).__name__
        store.x("UPDATE drill_custody SET result=? WHERE id=?", (f"mint error: {why}"[:200], cid))
        return False, "mint", f"could not be planted ({why})"
    found, detail = scorer(store, nonce, out, expected)
    store.x("UPDATE drill_custody SET found=?, result=? WHERE id=?", (int(found), detail[:200], cid))
    return found, None, detail


async def run_drill(store, deps: dict, plants: dict | None = None) -> dict:
    """Plant, score, retry once, purge, record. Never pushes to a person: notify is a sink for the whole run.
    A plant whose pipeline is not installed on this Guardian is recorded as 'not available' and does not fail the run."""
    _ensure(store)
    plants = plants or PLANTS
    sink: list = []

    async def _sink(device, category, message, escalate=False, **_kw):
        sink.append((device, category, message, escalate))
    drill_deps = {**(deps or {}), "notify": _sink}
    run_id = store.x("INSERT INTO drill_runs(ts,planted,found,cured,mint_error,pass,detail) VALUES(?,?,?,?,?,?,?)",
                     (int(time.time()), len(plants), 0, 0, 0, 0, "running"))
    found = cured = mint = na = 0
    missed: list[str] = []
    detail: dict[str, str] = {}
    try:
        for name, (expected, planter, scorer) in plants.items():
            ok, err, why = await _one_plant(store, drill_deps, run_id, name, secrets.token_hex(4), planter, scorer, expected)
            if ok:
                found += 1
                detail[name] = "found"
                continue
            if err == "na":
                na += 1
                detail[name] = why
                continue
            if err:
                mint += 1
                detail[name] = why
                continue
            # retry once with a fresh nonce: CURED when the second plant is found, otherwise named as missed
            ok2, err2, why2 = await _one_plant(store, drill_deps, run_id, name, secrets.token_hex(4), planter, scorer, expected)
            if ok2:
                cured += 1
                store.x("UPDATE drill_custody SET cured=1 WHERE run_id=? AND plant=? AND found=1", (run_id, name))
                detail[name] = f"cured on retry (first: {why})"
            elif err2:
                mint += 1
                detail[name] = why2
            else:
                missed.append(name)
                detail[name] = f"missed: {why2}"
    finally:
        purge_canaries(store)
    passed = found + cured + na == len(plants) and mint == 0 and not missed
    store.x("UPDATE drill_runs SET found=?, cured=?, mint_error=?, pass=?, detail=?, not_available=? WHERE id=?",
            (found, cured, mint, int(passed), json.dumps({"plants": detail, "sink": len(sink)}), na, run_id))
    return {"id": run_id, "ts": int(time.time()), "planted": len(plants), "found": found, "cured": cured, "mint_error": mint,
            "not_available": na, "pass": passed, "missed": missed, "detail": detail, "sink": len(sink)}


def last_drill(store) -> dict | None:
    r = store.q("SELECT * FROM drill_runs ORDER BY id DESC LIMIT 1")
    if not r:
        return None
    d = dict(r[0])
    try:
        d["detail"] = json.loads(d["detail"] or "{}")
    except (TypeError, ValueError):
        d["detail"] = {}
    d["pass"] = bool(d["pass"])
    return d


# ====================================================================== 4. gates, card, seal
PLANT_WORDS = {"text": "a scam text", "letter": "a scam letter", "hostname": "a free-Robux site", "computer": "a remote-control session",
               "payment": "a 'move your money' payment", "shortlink": "a disguised short link",
               "approval_replay": "a purchase approval reused on a changed cart", "agent_gift_card": "an AI assistant buying a gift card"}


def _check(cid: str, name: str, ok: bool, why: str, fix: str, detail: dict | None = None) -> dict:
    return {"check": cid, "name": name, "ok": bool(ok), "why": why, "fix": fix, "detail": detail or {}}


def _lan_watch(deps: dict):
    w = deps.get("lan_watch")
    if w is None:
        app = deps.get("app")
        w = getattr(getattr(app, "state", None), "lan_watch", None)
    return w


def _c1_surfaces(store, deps, household, hf, now) -> tuple[dict, dict]:
    problems, fixes, detail = [], [], {}
    status = _dep(deps, "dns_status", default=None)
    if status is None:
        detail["dns"] = "not reported"
    else:
        bound = status.get("bound", status.get("listeners", status.get("ok"))) if isinstance(status, dict) else status
        detail["dns"] = int(bound) if isinstance(bound, (int, bool)) else bool(bound)
        if not bound:
            problems.append("the DNS filter is not listening")
            fixes.append("Restart Security Center on the home PC (Admin → Status).")
    phones = [{"device": d["device"], "label": d.get("name") or "A family phone", "last_seen": int(d.get("last_seen") or 0)}
              for d in hf["linked"] if d.get("kind") == "phone"] or \
             [{"device": r["device"], "label": r["label"] or "A family phone", "last_seen": r["last_seen"] or 0}
              for r in store.q("SELECT device, label, last_seen FROM device_meta WHERE device NOT LIKE ? AND device NOT LIKE ?",
                               (CANARY_PREFIX + "%", GUEST_PREFIX + "%"))]
    stale = [p for p in phones if now - p["last_seen"] > 2 * DAY]
    detail["phones"] = {"linked": len(phones), "seen_48h": len(phones) - len(stale)}
    if not phones:
        problems.append("no phone is linked yet")
        fixes.append("Link a phone from Security Center → Devices.")
    for p in stale:
        days = (now - p["last_seen"]) // DAY if p["last_seen"] else None
        problems.append(f"{_possessive(p['label'])} has not been seen for {days} days" if days is not None else
                        f"{_possessive(p['label'])} has never checked in")
        fixes.append("Open the Guardian app on it.")
    ext = hf["extension_seen"]
    detail["extension_seen"] = ext
    if ext is not None and now - ext > EXTENSION_SEEN_S:
        problems.append("the browser extension has not checked in this week")
        fixes.append("Open the browser that has the Guardian extension, or re-link it from Security Center → Devices.")
    sen = hf["sentinel_seen"]
    detail["sentinel_seen"] = sen
    if hf["computers"] and (sen is None or now - sen > SENTINEL_SEEN_S):
        problems.append("the family computer has not reported in the last day")
        fixes.append("On that computer, check the Guardian sentinel is running (it starts with Windows).")
    ok = not problems
    return _check("C1", "SURFACES", ok, "Every protection surface has reported recently." if ok else "; ".join(problems).capitalize() + ".",
                  "" if ok else " ".join(dict.fromkeys(fixes)), detail), detail


def _c2_coverage(cov: dict) -> dict:
    ms = cov["members"]
    if not ms:
        return _check("C2", "COVERAGE", False, "Nobody is set up yet.", "Link a phone from Security Center → Devices, then set who it belongs to under Circle.",
                      {"members": 0})
    low = [m for m in ms if m["coverage"] < MIN_COVERAGE]
    detail = {"members": len(ms), "average": cov["average"], "lowest": cov["lowest"], "gaps": len(cov["gaps"])}
    if low:
        m = low[0]
        return _check("C2", "COVERAGE", False, f"{_possessive(m['label'])} is only {m['coverage']}% covered.",
                      m["gaps"][0] if m["gaps"] else "Set its type under Circle.", detail)
    if cov["gaps"]:
        return _check("C2", "COVERAGE", True, f"Everyone is at least {cov['lowest']}% covered; {len(cov['gaps'])} next action(s) listed.",
                      cov["gaps"][0], detail)
    return _check("C2", "COVERAGE", True, "Every member's protection layers are covered.", "", detail)


def _c3_recall(drill: dict | None) -> dict:
    if not drill:
        return _check("C3", "RECALL", False, "No drill has run yet.", "Run one from Admin → Assurance → Run drill now (it also runs daily at 04:00).",
                      {"drill": None})
    detail = {k: drill.get(k) or 0 for k in ("id", "ts", "planted", "found", "cured", "mint_error", "not_available")}
    if drill["pass"]:
        na = int(drill.get("not_available") or 0)
        notes = ([f"{drill['cured']} on a retry"] if drill["cured"] else []) +                 ([f"{na} not available on this Guardian"] if na else [])
        return _check("C3", "RECALL", True, f"The last drill found all {drill['planted'] - na} planted scams"
                      + (f" ({'; '.join(notes)})." if notes else "."), "", detail)
    missed = [PLANT_WORDS.get(k, k) for k, v in (drill["detail"].get("plants") or {}).items()
              if v != "found" and not v.startswith(("cured", "not available"))]
    return _check("C3", "RECALL", False, f"The last drill missed {', '.join(missed) or 'a plant'}.",
                  "Open Admin → Assurance for the detail; the detector for that plant needs a look.", detail)


def _c4_courts(led: dict) -> dict:
    detail = {"total": led["total"], **{k.lower(): v for k, v in led["counts"].items()}, "unbalanced": led["unbalanced"],
              "refuted_share": led["refuted_share"]}
    if not led["balanced"]:
        return _check("C4", "COURTS", False, f"{led['unbalanced']} serious alert(s) this week have no clean verdict.",
                      "Open Admin → Log → Courts; a push that failed after its verdict shows there.", detail)
    if led["total"] and led["refuted_share"] >= 0.5:
        return _check("C4", "COURTS", False, f"{int(led['refuted_share'] * 100)}% of this week's serious alerts were disproven by the court.",
                      "The detectors are crying wolf; see the refuted list under Admin → Log → Courts.", detail)
    return _check("C4", "COURTS", True, f"{led['total']} serious alert(s) this week, every one with a verdict.", "", detail)


FAMILY_WAIT_S = DAY


def family_waiting(store, household: str | None, now: int) -> int:
    """Pending L3 (family) purchase requests older than a day — 0 when there are none or purchases.py is not installed.
    Reads purchase_requests by column name; canary rows never count."""
    cols = _cols(store, "purchase_requests")
    level = "level" if "level" in cols else None
    state = next((c for c in ("decision", "status", "state") if c in cols), None)
    ts = next((c for c in ("ts", "created", "created_ts", "requested_ts") if c in cols), None)
    if not (level and state and ts):
        return 0
    where = [f"{level} IN ('family','L3','3')", f"{state}='pending'", f"{ts}<?"]
    args: list = [now - FAMILY_WAIT_S]
    who = next((c for c in ("member", "device") if c in cols), None)
    if who:
        where.append(f"COALESCE({who},'') NOT LIKE ?")
        args.append(CANARY_PREFIX + "%")
    where += [f"{c}=0" for c in ("canary", "synthetic") if c in cols]      # drills and "Try a tap" never wait on a person
    if household and "household" in cols:
        where.append("household=?")
        args.append(household)
    r = _q(store, f"SELECT COUNT(*) n FROM purchase_requests WHERE {' AND '.join(where)}", tuple(args))
    return int(r[0]["n"]) if r else 0


def _c5_workers(store, deps, drill, now, household: str | None = None) -> dict:
    problems, fixes, detail = [], [], {}
    old = store.q("SELECT MIN(ts) t FROM scan_queue WHERE status='pending'")[0]["t"]
    detail["scan_oldest_pending_s"] = (now - old) if old else 0
    if old and now - old > DAY:
        problems.append("the closer-look queue has been stuck for more than a day")
        fixes.append("Check the AI reader on the home PC (Admin → AI status).")
    w = _lan_watch(deps)
    if w is None:
        detail["lan_watch"] = "not wired"
    else:
        running = bool(getattr(w, "_tasks", None))
        detail["lan_watch"] = "running" if running else "stopped"
        if not running:
            problems.append("the home-devices watch is not running")
            fixes.append("Restart Security Center on the home PC.")
    detail["drill_age_s"] = (now - drill["ts"]) if drill else None
    if not drill or now - drill["ts"] > 26 * 3600:
        problems.append("the daily drill has not run in the last 26 hours")
        fixes.append("Run one from Admin → Assurance → Run drill now.")
    waiting = family_waiting(store, household, now)
    detail["family_waiting_24h"] = waiting
    if waiting:
        problems.append(f"{'a family approval has' if waiting == 1 else f'{waiting} family approvals have'} been waiting "
                        "for more than a day")
        fixes.append("Ask a verifier to approve or decline it under Guardian app → Money → Approvals (or on the family "
                     "page). Requests should expire on their own after a day; if this keeps happening, restart Security "
                     "Center on the home PC.")
    ok = not problems
    return _check("C5", "WORKERS", ok, "Background workers are keeping up." if ok else "; ".join(problems).capitalize() + ".",
                  "" if ok else " ".join(dict.fromkeys(fixes)), detail)


def _c6_backup(deps, now) -> dict:
    settings = deps.get("settings")
    directory = deps.get("backup_dir") or (Path(str(getattr(settings, "data_dir"))) / "backups" if getattr(settings, "data_dir", None) else None)
    if not directory:
        return _check("C6", "BACKUP", True, "No backup folder is configured here, so this check is skipped.", "", {"skipped": True})
    newest = max((p.stat().st_mtime for p in Path(directory).glob("guardian-*.db")), default=None)
    detail = {"age_h": round((now - newest) / 3600, 1) if newest else None}
    if newest is None:
        return _check("C6", "BACKUP", False, "No daily database copy has been made yet.",
                      "It is made on the first run after midnight; if it is missing after a day, restart Security Center.", detail)
    if now - newest > 36 * 3600:
        return _check("C6", "BACKUP", False, f"The daily database copy is {detail['age_h']} hours old.", "Restart Security Center on the home PC.", detail)
    return _check("C6", "BACKUP", True, f"The daily database copy is {detail['age_h']} hours old.", "", detail)


def seal_of(fields: dict, verdict: str) -> str:
    """sha256 of the canonical JSON of the card fields + verdict, 16 hex. Anyone can recompute it."""
    blob = json.dumps({"fields": fields, "verdict": verdict}, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def verify(card_dict: dict) -> dict:
    """Recompute the seal from a posted card. Tamper-evident: any change to the fields or verdict breaks it."""
    if not isinstance(card_dict, dict) or not isinstance(card_dict.get("fields"), dict) or not card_dict.get("verdict"):
        raise HTTPException(400, "Post the card exactly as it was given to you")
    expected = seal_of(card_dict["fields"], str(card_dict["verdict"]))
    ok = expected == str(card_dict.get("seal", ""))
    return {"valid": ok, "seal": expected, "message": "This card is genuine: the seal matches." if ok else
            "This card does not match its seal. It was changed after it was issued, or it was not issued by this Guardian."}


def headline(card_dict: dict) -> str:
    when = time.strftime("%H:%M", time.localtime(card_dict["generated"]))
    if card_dict["verdict"] == "CERTIFIED":
        return f"Protected — checked {len(card_dict['checks'])} ways at {when}, seal {card_dict['seal'][:4]}…"
    f = card_dict["failing"][0]
    return f"Not fully protected: {f['why'].rstrip('.')} — {f['fix']}".rstrip() if f["fix"] else f"Not fully protected: {f['why']}"


def card(store, deps: dict, household: str = "home", now: int | None = None, write_receipts: bool = True) -> dict:
    """The seal card: ~20 receipt-computed fields, six checks, verdict, seal and the honest failing list."""
    _ensure(store)
    now = int(now if now is not None else time.time())
    deps = deps or {}
    hf = _household_facts(store, deps, household, now)
    cov = coverage(store, deps, household, now)
    drill = last_drill(store)
    led = ledger(store)
    c1, c1d = _c1_surfaces(store, deps, household, hf, now)
    checks = [c1, _c2_coverage(cov), _c3_recall(drill), _c4_courts(led), _c5_workers(store, deps, drill, now, household), _c6_backup(deps, now)]
    fields = {
        "household": household, "members": len(cov["members"]), "coverage_average": cov["average"], "coverage_lowest": cov["lowest"],
        "gaps": len(cov["gaps"]), "verifiers": hf["verifiers"], "safe_word": hf["safe_word"], "payees": hf["payees"],
        "computers": hf["computers"], "phones_linked": c1d["phones"]["linked"], "phones_seen_48h": c1d["phones"]["seen_48h"],
        "extension_seen": hf["extension_seen"], "sentinel_seen": hf["sentinel_seen"], "dns": c1d["dns"],
        "lan_devices": hf["lan_total"], "lan_learned": hf["lan_learned"],
        "drill_ts": drill["ts"] if drill else None, "drill_planted": drill["planted"] if drill else 0,
        "drill_found": drill["found"] if drill else 0, "drill_cured": drill["cured"] if drill else 0,
        "court_total_7d": led["total"], "court_verified": led["counts"][VERIFIED], "court_conditional": led["counts"][CONDITIONAL],
        "court_refuted": led["counts"][REFUTED], "court_balanced": led["balanced"],
        "checks": {c["check"]: c["ok"] for c in checks}, "generated": now,
    }
    failing = [{"check": f"{c['check']} {c['name']}", "why": c["why"], "fix": c["fix"]} for c in checks if not c["ok"]]
    verdict = "CERTIFIED" if not failing else "PROCESS-COMPLETE"
    out = {"fields": fields, "checks": checks, "verdict": verdict, "seal": seal_of(fields, verdict), "failing": failing,
           "generated": now, "coverage": cov, "drill": drill,
           "court": {"counts": led["counts"], "total": led["total"], "balanced": led["balanced"], "refuted_share": led["refuted_share"]}}
    out["headline"] = headline(out)
    if write_receipts:
        for c in checks:
            store.x("INSERT INTO receipts(ts,check_id,ok,detail_json) VALUES(?,?,?,?)",
                    (now, c["check"], int(c["ok"]), json.dumps({"why": c["why"], **c["detail"]}, default=str)))
        store.x("DELETE FROM receipts WHERE ts<?", (now - 30 * DAY,))
    _last_card[household] = out
    return out


def summary(store, household: str) -> dict:
    """Family dashboard contribution: {verdict, seal, headline, checks, coverage: {members, gaps}, drill, court}."""
    c = _last_card.get(household)
    if not c or time.time() - c["generated"] > 3600:
        c = card(store, _mounted.get("deps") or {}, household)
    return {"verdict": c["verdict"], "seal": c["seal"], "headline": c["headline"], "generated": c["generated"],
            "checks": [{k: x[k] for k in ("check", "name", "ok", "why", "fix")} for x in c["checks"]],
            "failing": c["failing"], "coverage": {"members": c["coverage"]["members"], "gaps": c["coverage"]["gaps"],
                                                  "average": c["coverage"]["average"], "layers": c["coverage"]["layers"]},
            "drill": c["drill"], "court": c["court"]}


# ====================================================================== 5. the worker (daily drill + hourly card)
DRILL_HOUR = 4
CARD_REFRESH_S = 3600


def seconds_until(hour: int, now: float | None = None) -> float:
    """Seconds until the next local HH:00."""
    t = dt.datetime.fromtimestamp(now if now is not None else time.time())
    nxt = t.replace(hour=hour, minute=0, second=0, microsecond=0)
    if nxt <= t:
        nxt += dt.timedelta(days=1)
    return max(1.0, (nxt - t).total_seconds())


class AssuranceWorker:
    """start()/stop() like LanWatch: the drill at 04:00 local every day, the card refreshed every hour."""

    def __init__(self, store, deps: dict, hour: int = DRILL_HOUR, refresh_s: int = CARD_REFRESH_S):
        self.store, self.deps, self.hour, self.refresh_s = store, deps, hour, refresh_s
        self._tasks: list[asyncio.Task] = []
        self.routes: list[str] = []

    def start(self) -> None:
        if self._tasks:
            return
        loop = asyncio.get_running_loop()
        self._tasks = [loop.create_task(self._drill_loop()), loop.create_task(self._card_loop())]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks = []

    async def _drill_loop(self) -> None:
        while True:
            await asyncio.sleep(seconds_until(self.hour))
            try:
                await run_drill(self.store, self.deps)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("daily drill failed")

    async def _card_loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                card(self.store, self.deps, "home")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("card refresh failed")
            await asyncio.sleep(self.refresh_s)


# ====================================================================== routes
def mount(r, deps: dict) -> AssuranceWorker:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    _ensure(store)
    _mounted["deps"] = deps
    either = device_or_admin(device_auth, require_auth)
    worker = AssuranceWorker(store, deps)

    from .people import caregiver_guard   # a caregiver may read the family but never change who is what

    @r.post("/api/f/members/{device}/profile")
    async def member_profile(device: str, body: dict = Body(...), me: str | None = Depends(either),
                             _cg=Depends(caregiver_guard(deps, "set_member_type"))):
        return set_profile(store, household_for(deps, me), device[:80], str(body.get("type", "")).strip().lower(), body.get("label"))

    @r.get("/api/f/members")
    async def member_list(me: str | None = Depends(either)):
        household = household_for(deps, me)
        cov = coverage(store, deps, household)
        return {"members": cov["members"], "gaps": cov["gaps"], "average": cov["average"], "layers": list(LAYERS), "types": list(TYPES)}

    @r.post("/api/f/members/flags")
    async def member_flags(body: dict = Body(...), device: str = Depends(device_auth)):
        store.touch_device(device)
        flags = body.get("flags") if isinstance(body.get("flags"), dict) else body
        return {"ok": True, "flags": set_flags(store, device, flags)}

    @r.get("/api/f/assurance/card")
    async def assurance_card(me: str | None = Depends(either)):
        return card(store, deps, household_for(deps, me))

    @r.post("/api/f/assurance/verify")
    async def assurance_verify(body: dict = Body(...), _: str | None = Depends(either)):
        return verify(body.get("card") if isinstance(body.get("card"), dict) else body)

    @r.get("/api/f/assurance/court")
    async def assurance_court(_: Any = Depends(require_auth)):
        return ledger(store)

    @r.post("/api/f/assurance/drill")
    async def assurance_drill(_: Any = Depends(require_auth)):
        return await run_drill(store, deps)

    worker.routes = ["/api/f/members/{device}/profile", "/api/f/members", "/api/f/members/flags", "/api/f/assurance/card",
                     "/api/f/assurance/verify", "/api/f/assurance/court", "/api/f/assurance/drill"]
    return worker
