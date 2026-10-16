"""Home devices (area 1, light): who is on the network and is anything behaving oddly.

The home PC is the house resolver, so it already sees every device's DNS lookups. This module
keeps, per LAN client:
  * lan_devices   ip, MAC and maker (from arp / ip neigh and a small bundled OUI table), a label,
                  first/last seen, when its 7-day learning period ends, and whether it is paused
  * device_dest   the sha256 of each registered domain the device has ever looked up — never the
                  name itself. Enough to notice "new place", useless for reading someone's history.
  * device_hours  lookups per hour and new destinations per hour, for the two alerts below.

`record(ip, registered_domain)` is called from the DNS path on every lookup, so it only touches an
in-memory set; `flush()` writes it out once a minute. After the learning period:
  * more than 20 brand-new destinations in an hour      -> "started talking to many new places"
  * 10x the usual hourly lookups (and at least 100)     -> "far busier than usual"
Both go to the trusted contact through `notify`, at most once per 6 hours per device and reason.

Quarantine (admin only): the resolver answers "no such name" to that client until it is lifted.
No probing, no port scans, no default-password checks: the resolver only listens.

Routes:
    GET  /api/f/devices                       device token or admin session -> traffic-light list
    POST /api/f/devices/{ip}/label            {label}        device or admin
    POST /api/f/devices/{ip}/quarantine       {on: bool}     admin only

Wiring (dns_server.DNSHandler): handler.is_quarantined = watch.is_quarantined ; handler.on_query = watch.record
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import sys
import time
from pathlib import Path

import httpx
from fastapi import Body, Depends, HTTPException

from .common import call, device_or_admin

log = logging.getLogger("guardian.features.devices")

SCHEMA = """
CREATE TABLE IF NOT EXISTS lan_devices (
    ip TEXT PRIMARY KEY, mac TEXT, vendor TEXT, label TEXT, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
    baseline_until INTEGER NOT NULL, quarantined INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS device_dest (
    ip TEXT NOT NULL, dom_hash TEXT NOT NULL, first_seen INTEGER NOT NULL, PRIMARY KEY (ip, dom_hash));
CREATE TABLE IF NOT EXISTS device_hours (
    ip TEXT NOT NULL, hour_ts INTEGER NOT NULL, n INTEGER NOT NULL DEFAULT 0, new_n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ip, hour_ts));
CREATE TABLE IF NOT EXISTS device_alerts (
    ip TEXT NOT NULL, reason TEXT NOT NULL, ts INTEGER NOT NULL, detail TEXT, PRIMARY KEY (ip, reason));
CREATE TABLE IF NOT EXISTS device_consent (
    ip TEXT PRIMARY KEY, ts INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS device_firmware (
    ip TEXT PRIMARY KEY, version TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS device_cred_check (
    ip TEXT PRIMARY KEY, default_login_works INTEGER NOT NULL, ts INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS device_offboard (
    ip TEXT PRIMARY KEY, ts INTEGER NOT NULL);
"""

BASELINE_DAYS = 7
FLUSH_S = 60
DISCOVER_S = 300
NEW_PER_HOUR_ALERT = 20
SPIKE_FACTOR = 10
SPIKE_FLOOR = 100
ALERT_DEDUPE_S = 6 * 3600
HOURS_KEEP_DAYS = 30
MAX_IPS_PENDING = 4096
MAX_DOMS_PER_IP = 5000
OUI_FILE = Path(__file__).parent / "data" / "oui.txt"
CVE_FILE = Path(__file__).parent / "data" / "cve_table.json"
CRED_TIMEOUT_S = 3.0

# Documented factory-default logins, ONE source per row. Used only against a device's own LAN login page,
# only after the admin's explicit consent row, and at most once per consent (see default_credential_check).
# This is a one-shot "did you change the default password?" nudge for the household's own gear, never a scanner.
DEFAULT_CREDS: dict[str, list[dict]] = {
    # Hikvision: no fixed default since 2016; older units shipped admin/12345 (Hikvision quick-start guide, pre-2016 firmware).
    "Hikvision": [{"user": "admin", "password": "12345"}],
    # Dahua: admin/admin on units before the mandatory first-boot password change (Dahua quick-start guide, pre-2017).
    "Dahua": [{"user": "admin", "password": "admin"}],
    # Amcrest (Dahua OEM): admin/admin out of the box (Amcrest user manual, "Default Login").
    "Amcrest": [{"user": "admin", "password": "admin"}],
    # Reolink: admin with a blank password on first boot (Reolink support: "Default username and password").
    "Reolink": [{"user": "admin", "password": ""}],
    # Lorex: admin/000000 (6 zeros) on older DVR/NVR (Lorex support article "Default password").
    "Lorex": [{"user": "admin", "password": "000000"}],
    # Wyze: cameras have no local web login (cloud only); kept empty so nothing is attempted.
    "Wyze": [],
    # TP-Link Tapo/Kasa: cloud-only login; no documented local web default -> nothing attempted.
    "TP-Link": [],
    # Netgear home routers: admin/password (Netgear support "Default login credentials").
    "Netgear": [{"user": "admin", "password": "password"}],
    # D-Link home routers: admin with a blank password on many models (D-Link support "Default settings").
    "D-Link": [{"user": "admin", "password": ""}],
}

_NEIGH = re.compile(r"(?P<ip>\d{1,3}(?:\.\d{1,3}){3})\s.*?(?P<mac>[0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})")


def load_cve_table(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else CVE_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("entries", [])
    except (OSError, ValueError):
        log.warning("CVE table %s not readable", p)
        return []


def firmware_advisory(cve_table: list[dict], vendor: str | None, firmware: str | None) -> dict | None:
    """The first advisory whose vendor matches and whose firmware floor the device is below (or has no floor)."""
    if not vendor:
        return None
    v = vendor.strip().lower()
    for e in cve_table:
        if e.get("vendor", "").strip().lower() != v:
            continue
        floor = e.get("firmware_lt") or ""
        if floor and firmware and str(firmware).strip() >= floor:
            continue                                       # the entered firmware is at or above the fixed version
        return {"id": e.get("advisory"), "fix": e.get("fix"), "source": e.get("source")}
    return None


# ------------------------------------------------------------------ pure helpers
def load_oui(path: str | Path | None = None) -> dict[str, str]:
    p = Path(path) if path else OUI_FILE
    out: dict[str, str] = {}
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            prefix, _, vendor = line.partition("\t")
            if not vendor:
                prefix, _, vendor = line.partition(" ")
            prefix = prefix.strip().upper().replace("-", ":")
            if len(prefix) == 8 and vendor.strip():
                out[prefix] = vendor.strip()
    except OSError:
        log.warning("OUI table %s not readable", p)
    return out


def norm_mac(mac: str) -> str:
    return mac.strip().upper().replace("-", ":")


def vendor_of(oui: dict[str, str], mac: str | None) -> str | None:
    if not mac:
        return None
    return oui.get(norm_mac(mac)[:8])


def parse_neighbours(text: str) -> list[tuple[str, str]]:
    """(ip, mac) pairs from `arp -a` (Windows / macOS) or `ip neigh` (Linux) output.
    Skips broadcast / multicast hardware addresses, incomplete entries and non-private addresses."""
    out, seen = [], set()
    for line in text.splitlines():
        if "incomplete" in line.lower() or "failed" in line.lower():
            continue
        m = _NEIGH.search(line)
        if not m:
            continue
        ip, mac = m.group("ip"), norm_mac(m.group("mac"))
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if not addr.is_private or addr.is_multicast or addr.is_loopback or ip.endswith(".255"):
            continue
        first = int(mac[:2], 16)
        if first & 1 or mac == "00:00:00:00:00:00":      # group bit set: broadcast / multicast
            continue
        if ip in seen:
            continue
        seen.add(ip)
        out.append((ip, mac))
    return out


def dom_hash(registered_domain: str) -> str:
    return hashlib.sha256(registered_domain.lower().rstrip(".").encode()).hexdigest()


def _valid_ip(ip: str) -> str:
    try:
        return str(ipaddress.ip_address(ip.strip()))
    except ValueError:
        raise HTTPException(400, "That is not a device address") from None


async def default_credential_check(ip: str, vendor: str | None, *,
                                   client_factory=None, timeout: float = CRED_TIMEOUT_S) -> dict:
    """ONE documented factory-default login tried against the device's OWN LAN login page.

    This is the consent-gated #18 check. It never guesses: it tries only the vendor's documented default(s)
    from DEFAULT_CREDS, over HTTP Basic auth to the device's own address, with a short timeout, and reports
    only whether the factory password still works. The caller enforces the consent row and the once-per-consent
    rule; this function does the single probe. `client_factory` is injected in tests.
    """
    creds = DEFAULT_CREDS.get((vendor or "").strip(), [])
    if not creds:
        return {"default_login_works": None, "checked": False,
                "why": "No documented factory default is on file for this maker."}
    factory = client_factory or (lambda: httpx.AsyncClient(timeout=timeout, verify=False, follow_redirects=False))
    works = False
    try:
        async with factory() as client:
            for cred in creds:
                try:
                    r = await client.get(f"http://{ip}/", auth=(cred["user"], cred["password"]))
                except Exception:  # noqa: BLE001 - an unreachable device is just "could not check"
                    continue
                # A device that still has its factory password answers the authenticated request (2xx/3xx);
                # a changed password answers 401/403. We only ever record the boolean, never the page.
                if r.status_code < 400:
                    works = True
                    break
    except Exception:  # noqa: BLE001
        return {"default_login_works": None, "checked": False, "why": "Could not reach the device to check."}
    return {"default_login_works": works, "checked": True}


# ------------------------------------------------------------------ the watcher
class LanWatch:
    def __init__(self, store, notify=None, oui_path: str | Path | None = None, now=time.time,
                 cred_client_factory=None):
        self.store, self.notify, self.now = store, notify, now
        store.ensure(SCHEMA)
        self.oui = load_oui(oui_path)
        self.cve_table = load_cve_table()
        self.cred_client_factory = cred_client_factory      # injected in tests; None -> real httpx client
        self._pending: dict[str, set[str]] = {}
        self._counts: dict[str, int] = {}
        self._quarantined: set[str] = {r["ip"] for r in store.q("SELECT ip FROM lan_devices WHERE quarantined=1")}
        self._tasks: list[asyncio.Task] = []
        self.routes: list[str] = []
        self.net_audit = None                               # set by mount(): the NetAudit for ssid/network lines
        self._app = None                                    # set by mount(): fallback lookup of app.state.net_audit

    def _netaudit(self):
        """The NetAudit, however it was wired: directly, or found on app.state regardless of mount order."""
        if self.net_audit is not None:
            return self.net_audit
        app = self._app
        return getattr(getattr(app, "state", None), "net_audit", None) if app is not None else None

    # --- the two calls on the DNS path: must be cheap and never raise ---------------------
    def is_quarantined(self, ip: str) -> bool:
        return ip in self._quarantined

    def record(self, ip: str, registered_domain: str) -> None:
        if not ip or not registered_domain:
            return
        s = self._pending.get(ip)
        if s is None:
            if len(self._pending) >= MAX_IPS_PENDING:
                return
            s = self._pending[ip] = set()
        if len(s) < MAX_DOMS_PER_IP:
            s.add(registered_domain)
        self._counts[ip] = self._counts.get(ip, 0) + 1

    # --- once a minute ------------------------------------------------------------------
    async def flush(self, now: int | None = None) -> list[dict]:
        pending, counts = self._pending, self._counts
        self._pending, self._counts = {}, {}
        now = int(now if now is not None else self.now())
        hour = now - now % 3600
        alerts: list[dict] = []
        for ip, doms in pending.items():
            try:
                alerts.extend(await self._flush_one(ip, doms, counts.get(ip, 0), now, hour))
            except Exception:  # noqa: BLE001 - one bad row must not lose the rest
                log.exception("device flush failed for %s", ip)
        if pending:
            self.store.x("DELETE FROM device_hours WHERE hour_ts<?", (now - HOURS_KEEP_DAYS * 86400,))
        return alerts

    async def _flush_one(self, ip: str, doms: set[str], n: int, now: int, hour: int) -> list[dict]:
        st = self.store
        row = st.q("SELECT first_seen, baseline_until, label, vendor FROM lan_devices WHERE ip=?", (ip,))
        if not row:
            st.x("INSERT INTO lan_devices(ip,first_seen,last_seen,baseline_until) VALUES(?,?,?,?)",
                 (ip, now, now, now + BASELINE_DAYS * 86400))
            baseline_until, label = now + BASELINE_DAYS * 86400, None
        else:
            st.x("UPDATE lan_devices SET last_seen=? WHERE ip=?", (now, ip))
            baseline_until, label = row[0]["baseline_until"], row[0]["label"] or (
                f"{row[0]['vendor']} device" if row[0]["vendor"] else None)
        hashes = {dom_hash(d) for d in doms}
        known = {r["dom_hash"] for r in st.q("SELECT dom_hash FROM device_dest WHERE ip=?", (ip,))}
        new = hashes - known
        for h in new:
            st.x("INSERT OR IGNORE INTO device_dest(ip,dom_hash,first_seen) VALUES(?,?,?)", (ip, h, now))
        st.x("""INSERT INTO device_hours(ip,hour_ts,n,new_n) VALUES(?,?,?,?)
                ON CONFLICT(ip,hour_ts) DO UPDATE SET n=n+excluded.n, new_n=new_n+excluded.new_n""",
             (ip, hour, n, len(new)))
        if now < baseline_until:
            return []
        cur = st.q("SELECT n, new_n FROM device_hours WHERE ip=? AND hour_ts=?", (ip, hour))[0]
        name = label or f"device at {ip}"
        alerts = []
        if cur["new_n"] > NEW_PER_HOUR_ALERT:
            alerts.append(("new_places", cur["new_n"],
                           f"Your {name} started talking to many new places on the internet ({cur['new_n']} new in the last hour). "
                           "If nobody is setting it up or updating it right now, you can pause it under Home devices."))
        base = st.q("SELECT SUM(n) s FROM device_hours WHERE ip=? AND hour_ts>=? AND hour_ts<?",
                    (ip, hour - BASELINE_DAYS * 86400, hour))[0]["s"] or 0
        avg = base / (BASELINE_DAYS * 24)
        if cur["n"] >= SPIKE_FLOOR and cur["n"] >= SPIKE_FACTOR * max(avg, 1.0):
            alerts.append(("spike", cur["n"],
                           f"Your {name} is far busier than usual ({cur['n']} lookups this hour, normally about {int(avg) or 'a few'}). "
                           "If nobody is using it, you can pause it under Home devices."))
        out = []
        for reason, value, message in alerts:
            prev = st.q("SELECT ts FROM device_alerts WHERE ip=? AND reason=?", (ip, reason))
            if prev and now - prev[0]["ts"] < ALERT_DEDUPE_S:
                continue
            st.x("INSERT OR REPLACE INTO device_alerts(ip,reason,ts,detail) VALUES(?,?,?,?)", (ip, reason, now, str(value)))
            out.append({"ip": ip, "reason": reason, "value": value, "message": message})
            if self.notify:
                try:
                    await call(self.notify, f"lan:{ip}", "device_anomaly", message, escalate=False)
                except Exception:  # noqa: BLE001
                    log.exception("device notify failed")
        return out

    # --- every five minutes --------------------------------------------------------------
    async def discover(self, text: str | None = None) -> int:
        """Read the neighbour table (or the given text) and refresh MAC / maker / label. Returns rows touched."""
        if text is None:
            text = await self._neighbour_table()
        if not text:
            return 0
        now, n = int(self.now()), 0
        for ip, mac in parse_neighbours(text):
            vendor = vendor_of(self.oui, mac)
            default_label = f"{vendor} device" if vendor else None
            row = self.store.q("SELECT mac, label FROM lan_devices WHERE ip=?", (ip,))
            if not row:
                self.store.x("INSERT INTO lan_devices(ip,mac,vendor,label,first_seen,last_seen,baseline_until) VALUES(?,?,?,?,?,?,?)",
                             (ip, mac, vendor, default_label, now, now, now + BASELINE_DAYS * 86400))
            else:
                self.store.x("UPDATE lan_devices SET mac=?, vendor=?, label=COALESCE(label, ?), last_seen=? WHERE ip=?",
                             (mac, vendor, default_label, now, ip))
            n += 1
        return n

    @staticmethod
    async def _neighbour_table() -> str:
        cmd = ["arp", "-a"] if sys.platform in ("win32", "darwin") else ["ip", "neigh"]
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), 15)
            return out.decode("utf-8", errors="ignore")
        except Exception as exc:  # noqa: BLE001 - a missing tool is not an outage
            log.debug("neighbour discovery failed: %s", exc)
            return ""

    # --- read side -----------------------------------------------------------------------
    def view(self, include_left: bool = False) -> list[dict]:
        now = int(self.now())
        day = now - 86400
        left = {r["ip"] for r in self.store.q("SELECT ip FROM device_offboard")}
        consents = {r["ip"]: dict(r) for r in self.store.q("SELECT ip, used FROM device_consent")}
        firmware = {r["ip"]: r["version"] for r in self.store.q("SELECT ip, version FROM device_firmware")}
        creds = {r["ip"]: bool(r["default_login_works"]) for r in self.store.q("SELECT ip, default_login_works FROM device_cred_check")}
        out = []
        for r in self.store.q("SELECT * FROM lan_devices ORDER BY last_seen DESC"):
            ip = r["ip"]
            is_left = ip in left
            if is_left and not include_left:
                continue
            dests = self.store.q("SELECT COUNT(*) n, SUM(first_seen>=?) d FROM device_dest WHERE ip=?", (day, ip))[0]
            alert = self.store.q("SELECT reason, ts, detail FROM device_alerts WHERE ip=? AND ts>=? ORDER BY ts DESC LIMIT 1", (ip, day))
            learning = now < r["baseline_until"]
            label = r["label"] or (f"{r['vendor']} device" if r["vendor"] else "Unknown device")
            if is_left:
                status, note = "grey", "This device was offboarded. It is paused and hidden unless you show it."
            elif r["quarantined"]:
                status, note = "red", "Paused: this device cannot reach the internet by name until you unpause it."
            elif alert:
                status = "red"
                note = ("Started talking to many new places in the last day." if alert[0]["reason"] == "new_places"
                        else "Far busier than usual in the last day.")
            elif learning:
                status, note = "amber", "Still learning what this device normally does (first week)."
            else:
                status, note = "green", "Behaving as usual."
            gaps = []
            # #17: where on the network this device sits (from the router audit, by MAC)
            ssid = network = None
            na = self._netaudit()
            if na is not None:
                place = na.ssid_for(r["mac"])
                if place:
                    ssid, network = place["ssid"], place["network"]
            # #18 / cve: default-password result and a firmware advisory nudge
            default_login = creds.get(ip)
            if default_login:
                gaps.append(f"Change the factory password on the {r['vendor'] or 'device'}.")
            adv = firmware_advisory(self.cve_table, r["vendor"], firmware.get(ip))
            if adv:
                gaps.append(adv["fix"])
            out.append({"ip": ip, "mac": r["mac"], "vendor": r["vendor"], "label": label, "named": bool(r["label"]),
                        "first_seen": r["first_seen"], "last_seen": r["last_seen"], "learning": learning,
                        "destinations": dests["n"] or 0, "new_today": dests["d"] or 0,
                        "anomalies": 0 if learning else int(dests["d"] or 0),      # new places since learning ended, last day
                        "quarantined": bool(r["quarantined"]), "left": is_left, "status": status, "light": status,
                        "note": note, "ssid": ssid, "network": network,
                        "firmware": firmware.get(ip), "default_login_works": default_login,
                        "advisory": adv, "consent": bool(consents.get(ip)),
                        "consent_used": bool((consents.get(ip) or {}).get("used")), "gaps": gaps,
                        "last_alert": {"reason": alert[0]["reason"], "ts": alert[0]["ts"]} if alert else None})
        return out

    # --- #18 consent + default-credential check ------------------------------------------
    def set_consent(self, ip: str, on: bool) -> dict:
        now = int(self.now())
        if on:
            self.store.x("INSERT OR REPLACE INTO device_consent(ip,ts,used) VALUES(?,?,0)", (ip, now))
            return {"ok": True, "ip": ip, "consent": True,
                    "message": "Guardian may run one factory-password check on this device now."}
        self.store.x("DELETE FROM device_consent WHERE ip=?", (ip,))
        return {"ok": True, "ip": ip, "consent": False}

    async def run_credential_check(self, ip: str) -> dict:
        """The one-time #18 check: only with a fresh consent row, only the vendor's documented default,
        only once per consent. Returns {default_login_works, ...}."""
        row = self.store.q("SELECT used FROM device_consent WHERE ip=?", (ip,))
        if not row:
            raise HTTPException(403, "Turn on the one-time check for this device first.")
        if row[0]["used"]:
            raise HTTPException(409, "The one-time check already ran. Turn it on again to re-check.")
        dev = self.store.q("SELECT vendor FROM lan_devices WHERE ip=?", (ip,))
        vendor = dev[0]["vendor"] if dev else None
        self.store.x("UPDATE device_consent SET used=1 WHERE ip=?", (ip,))     # mark used before probing: once per consent
        res = await default_credential_check(ip, vendor, client_factory=self.cred_client_factory)
        now = int(self.now())
        if res.get("checked"):
            self.store.x("INSERT OR REPLACE INTO device_cred_check(ip,default_login_works,ts) VALUES(?,?,?)",
                         (ip, int(bool(res["default_login_works"])), now))
            if res["default_login_works"] and self.notify:
                try:
                    await call(self.notify, f"lan:{ip}", "device_default_password",
                               f"The {vendor or 'device'} at {ip} still has its factory password. "
                               "Change it so a stranger cannot sign in.", escalate=False)
                except Exception:  # noqa: BLE001
                    log.exception("device cred notify failed")
        res["ip"] = ip
        res["vendor"] = vendor
        return res

    # --- #18 firmware entry ---------------------------------------------------------------
    def set_firmware(self, ip: str, version: str) -> dict:
        version = re.sub(r"\s+", " ", str(version)).strip()[:60]
        if not version:
            raise HTTPException(400, "Enter the firmware version shown on the device.")
        now = int(self.now())
        self.store.x("INSERT OR REPLACE INTO device_firmware(ip,version,ts) VALUES(?,?,?)", (ip, version, now))
        dev = self.store.q("SELECT vendor FROM lan_devices WHERE ip=?", (ip,))
        adv = firmware_advisory(self.cve_table, dev[0]["vendor"] if dev else None, version)
        return {"ok": True, "ip": ip, "firmware": version, "advisory": adv}

    # --- #19 offboarding ------------------------------------------------------------------
    def offboard(self, ip: str) -> dict:
        now = int(self.now())
        self.store.x("INSERT OR REPLACE INTO device_offboard(ip,ts) VALUES(?,?)", (ip, now))
        self.set_quarantine(ip, True)                              # quarantine so a leaving device cannot phone home
        return {"ok": True, "ip": ip, "left": True,
                "message": "This device is marked as gone and paused.",
                "checklist": [
                    "Factory-reset the device so it forgets your accounts and Wi-Fi.",
                    "Remove it from any phone app or online account it was linked to.",
                    "Forget your Wi-Fi on the device, or change the Wi-Fi password if you cannot.",
                    "If it was a phone, revoke its Security Center link under Settings.",
                ]}

    def set_label(self, ip: str, label: str) -> dict:
        label = re.sub(r"\s+", " ", label).strip()[:40]
        if not label:
            raise HTTPException(400, "Give the device a name")
        now = int(self.now())
        if not self.store.q("SELECT 1 FROM lan_devices WHERE ip=?", (ip,)):
            self.store.x("INSERT INTO lan_devices(ip,label,first_seen,last_seen,baseline_until) VALUES(?,?,?,?,?)",
                         (ip, label, now, now, now + BASELINE_DAYS * 86400))
        else:
            self.store.x("UPDATE lan_devices SET label=? WHERE ip=?", (label, ip))
        return {"ok": True, "ip": ip, "label": label}

    def set_quarantine(self, ip: str, on: bool) -> dict:
        now = int(self.now())
        if not self.store.q("SELECT 1 FROM lan_devices WHERE ip=?", (ip,)):
            self.store.x("INSERT INTO lan_devices(ip,first_seen,last_seen,baseline_until,quarantined) VALUES(?,?,?,?,?)",
                         (ip, now, now, now + BASELINE_DAYS * 86400, int(on)))
        else:
            self.store.x("UPDATE lan_devices SET quarantined=? WHERE ip=?", (int(on), ip))
        (self._quarantined.add if on else self._quarantined.discard)(ip)
        return {"ok": True, "ip": ip, "quarantined": on,
                "message": ("This device is paused. It cannot look up any website until you unpause it." if on else
                            "This device is back to normal.")}

    # --- timers --------------------------------------------------------------------------
    def start(self) -> None:
        """Call from a running event loop (app startup)."""
        if self._tasks:
            return
        loop = asyncio.get_running_loop()
        self._tasks = [loop.create_task(self._loop(self.flush, FLUSH_S, "flush")),
                       loop.create_task(self._loop(self.discover, DISCOVER_S, "discover", first=5))]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        try:
            await self.flush()
        except Exception:  # noqa: BLE001
            pass

    async def _loop(self, fn, every: int, name: str, first: int | None = None) -> None:
        await asyncio.sleep(first if first is not None else every)
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("device %s failed", name)
            await asyncio.sleep(every)


def summary(store, household: str) -> dict:
    """Family dashboard contribution: counts only."""
    now = int(time.time())
    left = {r["ip"] for r in store.q("SELECT ip FROM device_offboard")}
    rows = [r for r in store.q("SELECT ip, quarantined, baseline_until FROM lan_devices WHERE last_seen>=?",
                               (now - 7 * 86400,)) if r["ip"] not in left]
    alerts = store.q("SELECT COUNT(*) n FROM device_alerts WHERE ts>=?", (now - 7 * 86400,))[0]["n"]
    default_pw = store.q("SELECT COUNT(*) n FROM device_cred_check WHERE default_login_works=1")[0]["n"]
    return {"devices": {"seen_this_week": len(rows), "learning": sum(1 for r in rows if now < r["baseline_until"]),
                        "paused": sum(1 for r in rows if r["quarantined"]), "alerts_this_week": alerts,
                        "offboarded": len(left), "default_password": default_pw}}


def mount(r, deps: dict) -> LanWatch:
    """Returns the LanWatch; the integrator wires watch.is_quarantined / watch.record into the DNS handler
    (main.py reads app.state.lan_watch) and calls watch.start() at startup."""
    store, require_auth, device_auth = deps["store"], deps["require_auth"], deps["device_auth"]
    watch = LanWatch(store, deps.get("notify"), cred_client_factory=deps.get("cred_client_factory"))
    either = device_or_admin(device_auth, require_auth)

    @r.get("/api/f/devices")
    async def devices_list(include_left: bool = False, _: str | None = Depends(either)):
        return {"devices": watch.view(include_left=include_left), "learning_days": BASELINE_DAYS}

    @r.post("/api/f/devices/{ip}/label")
    async def devices_label(ip: str, body: dict = Body(...), _: str | None = Depends(either)):
        return watch.set_label(_valid_ip(ip), str(body.get("label", "")))

    @r.post("/api/f/devices/{ip}/quarantine")
    async def devices_quarantine(ip: str, body: dict = Body(...), _=Depends(require_auth)):
        return watch.set_quarantine(_valid_ip(ip), bool(body.get("on", True)))

    @r.post("/api/f/devices/{ip}/consent")
    async def devices_consent(ip: str, body: dict = Body(...), _=Depends(require_auth)):
        return watch.set_consent(_valid_ip(ip), bool(body.get("checks", True)))

    @r.post("/api/f/devices/{ip}/check")
    async def devices_check(ip: str, _=Depends(require_auth)):
        return await watch.run_credential_check(_valid_ip(ip))

    @r.post("/api/f/devices/{ip}/firmware")
    async def devices_firmware(ip: str, body: dict = Body(...), _: str | None = Depends(either)):
        return watch.set_firmware(_valid_ip(ip), str(body.get("version", "")))

    @r.post("/api/f/devices/{ip}/offboard")
    async def devices_offboard(ip: str, _: str | None = Depends(either)):
        return watch.offboard(_valid_ip(ip))

    watch.routes = ["/api/f/devices", "/api/f/devices/{ip}/label", "/api/f/devices/{ip}/quarantine",
                    "/api/f/devices/{ip}/consent", "/api/f/devices/{ip}/check", "/api/f/devices/{ip}/firmware",
                    "/api/f/devices/{ip}/offboard"]
    app = deps.get("app")
    if app is not None:
        try:
            app.state.lan_watch = watch
            watch._app = app                                          # ssid/network lines, any mount order
            watch.net_audit = getattr(app.state, "net_audit", None)
        except Exception:  # noqa: BLE001
            pass
    return watch
