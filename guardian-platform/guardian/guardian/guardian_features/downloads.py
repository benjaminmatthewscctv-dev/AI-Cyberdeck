"""Download guard, server half (#13): the record of what was downloaded, the family's decision, and the
first-day watch on what a kept program talks to.

The analysis itself runs on the PC that holds the file (guardian/filescan.py `analyze`) or, for an Android
install, on the phone. This module only stores the result, replies with plain-English advice, raises a circle
alert for a dangerous file, and — after the person keeps a file — watches for 24 h: if the program reaches a
web address it never mentioned in its own code, the family is asked "keep it or remove it?".

    POST /api/f/downloads/scan            device  the sentinel/phone posts the analysis (or an APK's permissions)
    GET  /api/f/downloads                 device or admin   the list with the post-results view
    POST /api/f/downloads/{id}/decision   device  {keep|delete}  the person's first choice
    POST /api/f/downloads/{id}/observed   device  {hosts:[...]}  first-day watch: real connections seen
    POST /api/f/downloads/{id}/final      device  {keep|uninstall}  the choice after a flagged host

Privacy: only the file's own facts (name, hash, size, kind, score, findings) and the web addresses found
inside it / connected to are kept. No file contents.

Optional extra signal (Part 8): when `deps["download_hash_check"]` is set (shield_tools.py registers its
MetaDefender hash lookup there when the owner added METADEFENDER_KEY), a posted result with a sha256 is checked
once more on the server, within HASH_CHECK_BUDGET seconds; a hit adds a finding and can only raise the verdict.

Module name for AREA_MODULES: "downloads".
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from fastapi import Body, Depends, HTTPException

from .common import call, device_or_admin

log = logging.getLogger("guardian.features.downloads")

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT, machine TEXT, ts INTEGER NOT NULL, name TEXT, sha256 TEXT,
    size INTEGER, kind TEXT, score INTEGER NOT NULL DEFAULT 0, verdict TEXT NOT NULL DEFAULT 'safe',
    findings_json TEXT NOT NULL DEFAULT '[]', expected_hosts_json TEXT NOT NULL DEFAULT '[]',
    decision TEXT, decided_ts INTEGER, watch_until INTEGER, final TEXT, flagged_hosts_json TEXT NOT NULL DEFAULT '[]');
"""

WATCH_HOURS = 24
HASH_CHECK_BUDGET = 6.0   # seconds for the optional server-side hash lookup
MAX_HOSTS = 400

# Android installers that are real app stores: an install from one of these is ordinary.
STORE_INSTALLERS = {
    "com.android.vending",             # Google Play
    "com.amazon.venezia",              # Amazon Appstore
    "com.sec.android.app.samsungapps", # Samsung Galaxy Store
    "com.huawei.appmarket",            # Huawei AppGallery
    "com.google.android.packageinstaller", "com.android.packageinstaller",   # system installer (sideload UI)
}
# A sideload from the system installer / a browser / an unknown source is "unknown".
UNKNOWN_INSTALLERS = {"", None, "com.android.packageinstaller", "com.google.android.packageinstaller"}


def _advice(verdict: str) -> str:
    return {
        "danger": "Delete it. If someone on the phone or in a message told you to install this, that was the scam.",
        "caution": "Only keep it if you know exactly where it came from and expected it. When in doubt, delete it.",
        "safe": "Nothing stood out. Keep it if you were expecting it.",
    }[verdict]


# ---------------------------------------------------------------- APK permission scoring
def _caps(perms: list[str]) -> set[str]:
    """Map Android permission strings to the capabilities we reason about."""
    caps = set()
    for p in perms or []:
        u = str(p).upper()
        if "SMS" in u:
            caps.add("sms")
        if "ACCESSIBILITY" in u:
            caps.add("accessibility")
        if "SYSTEM_ALERT_WINDOW" in u or "DISPLAY_OVER" in u:
            caps.add("overlay")
        if "VPN" in u:
            caps.add("vpn")
        if "DEVICE_ADMIN" in u:
            caps.add("device_admin")
        if "READ_CONTACTS" in u:
            caps.add("contacts")
        if "REQUEST_INSTALL_PACKAGES" in u or "INSTALL_PACKAGES" in u:
            caps.add("install")
        if "NOTIFICATION_LISTENER" in u or "BIND_NOTIFICATION" in u:
            caps.add("notif")
        if "RECORD_AUDIO" in u:
            caps.add("mic")
        if "READ_CALL_LOG" in u or "CALL_LOG" in u:
            caps.add("call_log")
    return caps


def score_apk(name: str, permissions: list[str], installer: str | None, signed_by_store: bool) -> dict:
    """Score an Android install by the *combinations* of permissions it asks for, plus where it came from.
    Returns the same shape as filescan.analyze: {name, kind, score, verdict, findings, expected_hosts, advice}."""
    caps = _caps(permissions)
    unknown_src = (not signed_by_store) and (installer in UNKNOWN_INSTALLERS or installer not in STORE_INSTALLERS)
    findings: list[dict] = []
    hard = False
    add = lambda what, detail, weight: findings.append({"what": what, "detail": detail, "weight": weight})

    if unknown_src:
        add("Not from an app store", "This app was installed from outside Google Play or another trusted store.", 15)
    elif signed_by_store:
        add("From an app store", "Installed through a trusted app store.", -10)

    # the dangerous pairings: remote-control / bank-overlay / SMS-theft malware patterns
    if "accessibility" in caps and "overlay" in caps:
        add("Can watch the screen and draw over it", "Together these let an app read what you type and put fake screens over your bank app. This is the classic bank-takeover pattern.", 55)
        hard = True
    if "accessibility" in caps and "sms" in caps:
        add("Can read the screen and your texts", "An app that can both read the screen and read texts can take over accounts protected by text codes.", 50)
        hard = True
    if "accessibility" in caps and "device_admin" in caps:
        add("Can control the screen and lock the phone", "Device-admin plus accessibility is used to lock people out and resist removal.", 45)
        hard = True
    if "overlay" in caps and "sms" in caps:
        add("Can draw fake screens and read texts", "A common pattern for stealing bank log-ins and the codes texted to confirm them.", 35)
    if "vpn" in caps and unknown_src:
        add("Reroutes all your internet", "A VPN app from outside a store can watch or redirect everything the phone does.", 40)
    if "accessibility" in caps and unknown_src:
        add("Screen control from an unknown app", "Accessibility access from a sideloaded app is rarely needed and is dangerous.", 35)
    if "install" in caps and unknown_src:
        add("Can install more apps", "A sideloaded app that can install other apps can add more without asking.", 25)
    if "notif" in caps and "sms" in caps:
        add("Can read notifications and texts", "Enough to capture the codes other apps and banks send.", 25)
    if {"mic", "call_log", "contacts"} & caps and unknown_src:
        add("Reaches into calls, contacts or the microphone", "A sideloaded app asking for these is worth a careful look.", 15)

    if not findings or (len(findings) == 1 and findings[0]["weight"] < 0):
        add("Nothing unusual", "The app's permissions look ordinary for its kind.", 0)

    score = max(0, min(100, sum(f["weight"] for f in findings)))
    if hard:
        score = max(score, 70)
    verdict = "danger" if score >= 70 else "caution" if score >= 40 else "safe"
    return {"name": name, "kind": "apk", "sha256": "", "size": 0, "score": score, "verdict": verdict,
            "findings": sorted(findings, key=lambda f: -f["weight"]), "expected_hosts": [], "advice": _advice(verdict)}


# ---------------------------------------------------------------- store
def _reg(host: str) -> str:
    host = str(host).strip().lower().rstrip(".")
    try:
        from .. import domains
        if domains.is_ip(host):                    # a bare IP is kept as-is, not folded to a registered domain
            return host
        return domains.registered_domain(host) or host
    except Exception:  # noqa: BLE001
        if host.replace(".", "").isdigit() or ":" in host:   # IPv4 / IPv6
            return host
        parts = host.split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else host


class Downloads:
    def __init__(self, store, notify=None, household_of=None, now=time.time):
        self.store, self.notify, self.now = store, notify, now
        self.household_of = household_of or (lambda d: "home")
        store.ensure(SCHEMA)

    def record(self, device: str, body: dict) -> dict:
        """Store a scan result. For an APK (kind == 'apk' or permissions present) the server scores it;
        otherwise the body is a filescan.analyze result the sentinel computed on the PC."""
        now = int(self.now())
        machine = str(body.get("machine") or "")[:80]
        is_apk = body.get("kind") == "apk" or "permissions" in body
        if is_apk:
            res = score_apk(str(body.get("name", ""))[:200], body.get("permissions") or [],
                            body.get("installer"), bool(body.get("signed_by_store")))
            kind = "apk"
        else:
            res = body
            kind = str(res.get("kind") or "unknown")
        verdict = str(res.get("verdict") or "safe")
        score = int(res.get("score") or 0)
        findings = res.get("findings") or []
        expected_set = {_reg(h) for h in (res.get("expected_hosts") or []) if h}
        origin = str(body.get("origin_url") or res.get("origin_url") or "")   # the site it came from is "expected"
        if origin:
            m = re.match(r"^\w+://([^/:]+)", origin)
            if m:
                expected_set.add(_reg(m.group(1)))
        expected = sorted(expected_set)[:MAX_HOSTS]
        rid = self.store.x(
            "INSERT INTO downloads(device,machine,ts,name,sha256,size,kind,score,verdict,findings_json,expected_hosts_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (device, machine, now, str(res.get("name", ""))[:200], str(res.get("sha256", "")), int(res.get("size") or 0),
             kind, score, verdict, self.store.dumps(findings), self.store.dumps(expected)))
        return {"id": rid, "verdict": verdict, "score": score, "advice": res.get("advice") or _advice(verdict),
                "findings": findings, "name": res.get("name", "")}

    def _get(self, rid: int) -> dict:
        row = self.store.q("SELECT * FROM downloads WHERE id=?", (rid,))
        if not row:
            raise HTTPException(404, "No such download")
        return dict(row[0])

    def decide(self, rid: int, keep: bool) -> dict:
        d = self._get(rid)
        now = int(self.now())
        watch_until = now + WATCH_HOURS * 3600 if keep else None
        self.store.x("UPDATE downloads SET decision=?, decided_ts=?, watch_until=? WHERE id=?",
                     ("keep" if keep else "delete", now, watch_until, rid))
        if keep:
            msg = ("Kept. Guardian will watch for a day and let you know if it reaches a server it never mentioned."
                   if d["verdict"] != "danger" else
                   "Kept against advice. Guardian will watch it closely for a day.")
        else:
            msg = "Removed. Nothing to worry about."
        return {"ok": True, "id": rid, "decision": "keep" if keep else "delete", "watch_until": watch_until, "message": msg}

    async def observed(self, rid: int, hosts: list[str]) -> dict:
        d = self._get(rid)
        now = int(self.now())
        expected = set(json.loads(d["expected_hosts_json"] or "[]"))
        already = set(json.loads(d["flagged_hosts_json"] or "[]"))
        new_flagged = []
        for h in (hosts or [])[:MAX_HOSTS]:
            reg = _reg(str(h))
            if reg and reg not in expected and reg not in already:
                already.add(reg)
                new_flagged.append(reg)
        if new_flagged:
            self.store.x("UPDATE downloads SET flagged_hosts_json=? WHERE id=?",
                         (self.store.dumps(sorted(already)), rid))
            label = d["name"] or "The program you kept"
            msg = (f"{label} is talking to a server it never mentioned: {', '.join(new_flagged[:3])} — "
                   "keep it or remove it?")
            if self.notify:
                try:
                    await call(self.notify, d["device"], "download_watch", msg, escalate=True)
                except Exception:  # noqa: BLE001
                    log.exception("download observed notify failed")
            return {"ok": True, "id": rid, "flagged_hosts": new_flagged, "message": msg, "ask": True}
        return {"ok": True, "id": rid, "flagged_hosts": [], "ask": False}

    def finalize(self, rid: int, keep: bool) -> dict:
        self._get(rid)
        now = int(self.now())
        self.store.x("UPDATE downloads SET final=?, watch_until=?, decided_ts=? WHERE id=?",
                     ("keep" if keep else "uninstall", None, now, rid))
        return {"ok": True, "id": rid, "final": "keep" if keep else "uninstall",
                "message": "Kept." if keep else "Marked to remove. Uninstall it on the computer or phone that has it."}

    def view(self) -> list[dict]:
        now = int(self.now())
        out = []
        for r in self.store.q("SELECT * FROM downloads ORDER BY ts DESC LIMIT 200"):
            watching = bool(r["decision"] == "keep" and r["watch_until"] and r["watch_until"] > now and not r["final"])
            out.append({"id": r["id"], "device": r["device"], "machine": r["machine"], "ts": r["ts"],
                        "name": r["name"], "sha256": r["sha256"], "size": r["size"], "kind": r["kind"],
                        "score": r["score"], "verdict": r["verdict"], "findings": json.loads(r["findings_json"] or "[]"),
                        "advice": _advice(r["verdict"]), "decision": r["decision"], "final": r["final"],
                        "watching": watching, "watch_until": r["watch_until"],
                        "flagged_hosts": json.loads(r["flagged_hosts_json"] or "[]")})
        return out


def summary(store, household: str) -> dict:
    now = int(time.time())
    quarantined = store.q("SELECT COUNT(*) n FROM downloads WHERE decision IS NULL OR decision='delete'")[0]["n"]
    watching = store.q("SELECT COUNT(*) n FROM downloads WHERE decision='keep' AND watch_until>? AND final IS NULL", (now,))[0]["n"]
    flagged = store.q("SELECT COUNT(*) n FROM downloads WHERE flagged_hosts_json NOT IN ('[]','')")[0]["n"]
    return {"downloads": {"quarantined": quarantined, "watching": watching, "flagged": flagged}}


def mount(r, deps: dict) -> Downloads:
    store, require_auth, device_auth = deps["store"], deps["require_auth"], deps["device_auth"]
    dl = Downloads(store, deps.get("notify"), deps.get("household_of"))
    either = device_or_admin(device_auth, require_auth)

    @r.post("/api/f/downloads/scan")
    async def scan(body: dict = Body(...), device: str = Depends(device_auth)):
        body = await enrich_with_hash_check(body, deps.get("download_hash_check"))
        res = dl.record(device, body)
        if res["verdict"] == "danger" and deps.get("notify"):
            try:
                await call(deps["notify"], device, "download",
                           f"A dangerous download was found on a family device: {res['name'] or 'a file'}. "
                           "It was held — do not open it.", escalate=True)
            except Exception:  # noqa: BLE001
                log.exception("download scan notify failed")
        return res

    @r.get("/api/f/downloads")
    async def downloads_list(_: str | None = Depends(either)):
        return {"downloads": dl.view(), "watch_hours": WATCH_HOURS}

    @r.post("/api/f/downloads/{rid}/decision")
    async def decision(rid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        return dl.decide(rid, _keep(body, ("keep", "delete")))

    @r.post("/api/f/downloads/{rid}/observed")
    async def observed(rid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        return await dl.observed(rid, list(body.get("hosts") or []))

    @r.post("/api/f/downloads/{rid}/final")
    async def final(rid: int, body: dict = Body(...), device: str = Depends(device_auth)):
        return dl.finalize(rid, _keep(body, ("keep", "uninstall")))

    dl.routes = ["/api/f/downloads/scan", "/api/f/downloads", "/api/f/downloads/{id}/decision",
                 "/api/f/downloads/{id}/observed", "/api/f/downloads/{id}/final"]
    return dl


async def enrich_with_hash_check(body: dict, check) -> dict:
    """Fold an optional extra hash lookup into a sentinel's analysis. Never lowers a score; skipped for APKs, for
    a body without a sha256, and when the sentinel's own analysis already used the same source."""
    sha = str(body.get("sha256") or "")
    if not check or not sha or body.get("kind") == "apk" or "permissions" in body:
        return body
    findings = list(body.get("findings") or [])
    if any("MetaDefender" in str(f.get("detail", "")) for f in findings if isinstance(f, dict)):
        return body
    try:
        rep = await asyncio.wait_for(call(check, sha), HASH_CHECK_BUDGET)
    except Exception:  # noqa: BLE001 - an extra lookup is never a reason to fail the scan
        rep = None
    if not rep or not (rep.get("known_bad") or rep.get("suspicious")):
        return body
    src = ", ".join(rep.get("sources") or ["a virus scanner"])
    score = int(body.get("score") or 0)
    if rep.get("known_bad"):
        findings.append({"what": "Known malware", "weight": 100,
                         "detail": f"This exact file is on a malware list ({rep.get('family') or 'malware'}, {src})."})
        score = 100
    else:
        findings.append({"what": "Flagged by a few virus scanners", "weight": 30,
                         "detail": f"{rep.get('detections') or 'Some'} of {rep.get('engines') or 'the'} virus scanners "
                                   f"that checked this exact file flagged it ({src})."})
        score = min(100, score + 30)
    verdict = "danger" if score >= 70 else "caution" if score >= 40 else "safe"
    out = dict(body, findings=sorted(findings, key=lambda f: -int(f.get("weight") or 0)), score=score, verdict=verdict)
    if verdict != body.get("verdict"):
        out["advice"] = _advice(verdict)
    return out


def _keep(body: dict, options: tuple[str, str]) -> bool:
    val = str(body.get("decision") or body.get("choice") or "").lower()
    if val not in options:
        # also accept a bare key, e.g. {"keep": true}
        if body.get("keep") is True:
            return True
        if body.get(options[1]) is True:
            return False
        raise HTTPException(400, f"Choose {options[0]} or {options[1]}")
    return val == options[0]
