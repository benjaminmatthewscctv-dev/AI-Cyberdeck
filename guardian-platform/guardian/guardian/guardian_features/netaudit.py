"""Router audit (area 1, #16/#17): a read-only look at the home router through the UniFi API.

Guardian never changes a router setting and never scans. When the household runs a UniFi gateway it can
give Guardian a read-only API key (env UNIFI_URL, UNIFI_API_KEY). Once a week Guardian reads:

  * the client list (which SSID / network each device is on, by MAC), so the devices screen can say
    "this camera is on the main network — move it to the IoT/guest network"
  * the site and network settings, and turns them into five plain-English checks:
        guest_isolation_on   guests cannot reach the cameras and PCs
        upnp_off             apps cannot open holes in the router by themselves
        wan_admin_off        the router's settings page is not reachable from the internet
        firmware_current     the router is running the latest firmware
        no_iot_port_forwards nothing is forwarding the internet straight to a camera / NVR

Unconfigured (no key) is not a failure: the status simply says router auditing is not set up and how to
set it up. Every HTTP call goes through an injectable client factory so the tests use a fake.

    GET  /api/f/net/audit        admin session (or linked device) -> last audit + checks + client list
    POST /api/f/net/audit/run    admin -> read the router now (no-op when unconfigured)

Module name for AREA_MODULES: "netaudit".
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Callable

import httpx
from fastapi import Body, Depends

from .common import call, device_or_admin

log = logging.getLogger("guardian.features.netaudit")

SCHEMA = """
CREATE TABLE IF NOT EXISTS net_audit (
    id INTEGER PRIMARY KEY CHECK (id = 1), ts INTEGER NOT NULL, configured INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '', checks_json TEXT NOT NULL DEFAULT '[]', gaps_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS net_clients (
    mac TEXT PRIMARY KEY, name TEXT, ssid TEXT, network TEXT, is_guest INTEGER NOT NULL DEFAULT 0,
    wired INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);
"""

AUDIT_EVERY_S = 7 * 86400
TIMEOUT_S = 8.0
# A "main" network name that a camera / NVR should not be sitting on. Everything else (IoT, Guest, Cameras)
# is treated as already-segregated.
MAIN_NETWORKS = {"lan", "default", "main"}


def _unifi_env() -> tuple[str, str, str]:
    url = (os.environ.get("UNIFI_URL") or "").strip().rstrip("/")
    key = (os.environ.get("UNIFI_API_KEY") or "").strip()
    site = (os.environ.get("UNIFI_SITE") or "default").strip()
    return url, key, site


def _check(cid: str, ok: bool | None, why: str, fix: str) -> dict:
    return {"id": cid, "ok": ok, "why": why, "fix": fix}


def build_checks(settings: dict, port_forwards: list[dict]) -> list[dict]:
    """Turn the router's settings into five plain-English checks. `settings` and `port_forwards` are the
    normalised shapes read from the UniFi API (see NetAudit._read)."""
    checks: list[dict] = []

    guest_iso = settings.get("guest_isolation")
    checks.append(_check(
        "guest_isolation_on", bool(guest_iso),
        "Guest Wi-Fi is kept away from your cameras and computers." if guest_iso else
        "Guests on the guest Wi-Fi can reach your cameras and computers.",
        "" if guest_iso else "In the router app, turn on Guest Network isolation."))

    upnp = settings.get("upnp")
    checks.append(_check(
        "upnp_off", upnp is False,
        "Apps cannot open holes in your router by themselves (UPnP is off)." if upnp is False else
        "UPnP is on, so any app or device can open your router to the internet.",
        "" if upnp is False else "In the router app, turn off UPnP unless a game console needs it."))

    wan_admin = settings.get("wan_admin")
    checks.append(_check(
        "wan_admin_off", wan_admin is False,
        "The router's settings page cannot be opened from the internet." if wan_admin is False else
        "The router's settings page can be reached from the internet, which is risky.",
        "" if wan_admin is False else "In the router app, turn off remote/WAN administration."))

    fw = settings.get("firmware_current")
    checks.append(_check(
        "firmware_current", fw if fw is not None else None,
        "The router is running the latest firmware." if fw else
        ("Update is available for the router firmware." if fw is False else
         "The router did not report whether its firmware is current."),
        "" if fw else "In the router app, install the firmware update."))

    iot_forwards = [p for p in port_forwards if p.get("to_iot")]
    checks.append(_check(
        "no_iot_port_forwards", len(iot_forwards) == 0,
        "Nothing is forwarding the internet straight to a camera or NVR." if not iot_forwards else
        f"{len(iot_forwards)} port-forward(s) point the internet straight at a camera/NVR.",
        "" if not iot_forwards else
        "In the router app, remove the port-forward(s) to your cameras; use the camera maker's cloud app instead."))
    return checks


class NetAudit:
    def __init__(self, store, notify=None, client_factory: Callable[[], httpx.AsyncClient] | None = None,
                 now=time.time):
        self.store, self.notify, self.now = store, notify, now
        store.ensure(SCHEMA)
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=TIMEOUT_S, verify=True))
        self._task = None

    # ---------------------------------------------------------------- config
    @staticmethod
    def configured() -> bool:
        url, key, _ = _unifi_env()
        return bool(url and key)

    # ---------------------------------------------------------------- the read
    async def _api(self, client: httpx.AsyncClient, url: str, key: str, path: str) -> dict | list:
        r = await client.get(url + path, headers={"X-API-KEY": key, "Accept": "application/json"})
        r.raise_for_status()
        return r.json()

    async def _read(self) -> dict:
        """Read the UniFi API and return {settings, port_forwards, clients}. Normalised shapes only."""
        url, key, site = _unifi_env()
        base = f"/proxy/network/integration/v1/sites/{site}"
        async with self.client_factory() as client:
            clients_raw = await self._api(client, url, key, f"{base}/clients")
            settings_raw = await self._api(client, url, key, f"{base}/settings")
        clients = clients_raw.get("data", clients_raw) if isinstance(clients_raw, dict) else clients_raw
        settings = settings_raw.get("data", settings_raw) if isinstance(settings_raw, dict) else settings_raw
        if isinstance(settings, list):                     # some firmwares return a list of setting sections
            merged: dict = {}
            for sec in settings:
                if isinstance(sec, dict):
                    merged.update(sec)
            settings = merged
        norm_settings = {
            "guest_isolation": _as_bool(settings.get("guest_isolation") if "guest_isolation" in settings
                                        else settings.get("guest_network_isolation")),
            "upnp": _as_bool(settings.get("upnp_enabled") if "upnp_enabled" in settings else settings.get("upnp")),
            "wan_admin": _as_bool(settings.get("wan_admin") if "wan_admin" in settings
                                  else settings.get("remote_access_enabled")),
            "firmware_current": _firmware_current(settings),
        }
        port_forwards = []
        for pf in (settings.get("port_forwards") or []):
            if not isinstance(pf, dict):
                continue
            net = str(pf.get("fwd_network") or pf.get("dst_network") or "").lower()
            port_forwards.append({"name": pf.get("name", ""), "to_iot": _looks_iot(net) or bool(pf.get("to_iot"))})
        norm_clients = []
        for c in (clients if isinstance(clients, list) else []):
            if not isinstance(c, dict):
                continue
            mac = str(c.get("mac") or c.get("macAddress") or "").upper().replace("-", ":")
            if not mac:
                continue
            network = str(c.get("network") or c.get("networkName") or c.get("essid") or "")
            norm_clients.append({
                "mac": mac, "name": c.get("name") or c.get("hostname") or "",
                "ssid": str(c.get("essid") or c.get("ssid") or ""),
                "network": network, "is_guest": bool(c.get("is_guest") or c.get("guest")),
                "wired": bool(c.get("is_wired") or c.get("wired"))})
        return {"settings": norm_settings, "port_forwards": port_forwards, "clients": norm_clients}

    async def run(self) -> dict:
        """Read the router now and store the result. Safe to call when unconfigured (records a status only)."""
        now = int(self.now())
        if not self.configured():
            self.store.x("INSERT OR REPLACE INTO net_audit(id,ts,configured,error,checks_json,gaps_json) "
                         "VALUES(1,?,0,'',?,?)", (now, "[]", "[]"))
            return self.status()
        try:
            data = await self._read()
        except Exception as exc:  # noqa: BLE001 - a router that is down or a bad key is not an outage
            msg = (str(exc).splitlines() or ["could not reach the router"])[0][:160]
            log.warning("router audit failed: %s", msg)
            self.store.x("INSERT OR REPLACE INTO net_audit(id,ts,configured,error,checks_json,gaps_json) "
                         "VALUES(1,?,1,?,?,?)", (now, msg, "[]", "[]"))
            return self.status()
        checks = build_checks(data["settings"], data["port_forwards"])
        self.store.x("DELETE FROM net_clients")
        for c in data["clients"]:
            self.store.x("INSERT OR REPLACE INTO net_clients(mac,name,ssid,network,is_guest,wired,ts) "
                         "VALUES(?,?,?,?,?,?,?)",
                         (c["mac"], c["name"], c["ssid"], c["network"], int(c["is_guest"]), int(c["wired"]), now))
        gaps = self._gaps(data["clients"])
        self.store.x("INSERT OR REPLACE INTO net_audit(id,ts,configured,error,checks_json,gaps_json) "
                     "VALUES(1,?,1,'',?,?)",
                     (now, self.store.dumps(checks), self.store.dumps(gaps)))
        if self.notify:
            failed = [c for c in checks if c["ok"] is False]
            if failed:
                msg = ("Your home router has a setting worth fixing: " + failed[0]["why"] + " " + failed[0]["fix"]).strip()
                try:
                    await call(self.notify, "router", "router_audit", msg, escalate=False)
                except Exception:  # noqa: BLE001
                    log.exception("router audit notify failed")
        return self.status()

    def _gaps(self, clients: list[dict]) -> list[dict]:
        """Devices that look like a camera / NVR but sit on the main network."""
        out = []
        for c in clients:
            net = (c.get("network") or "").strip().lower()
            looks_cam = _looks_camera(c.get("name") or "") or _looks_camera(c.get("ssid") or "")
            if looks_cam and (not net or net in MAIN_NETWORKS) and not c.get("is_guest"):
                label = c.get("name") or c["mac"]
                out.append({"mac": c["mac"], "name": label,
                            "message": f"This {label} is on your main network — move it to the IoT or guest network "
                                       "so a hacked camera cannot reach your computers."})
        return out

    def ssid_for(self, mac: str | None) -> dict | None:
        if not mac:
            return None
        row = self.store.q("SELECT ssid, network, is_guest FROM net_clients WHERE mac=?",
                           (mac.upper().replace("-", ":"),))
        if not row:
            return None
        return {"ssid": row[0]["ssid"] or None, "network": row[0]["network"] or None, "guest": bool(row[0]["is_guest"])}

    # ---------------------------------------------------------------- read side
    def status(self) -> dict:
        row = self.store.q("SELECT * FROM net_audit WHERE id=1")
        if not row:
            return {"configured": self.configured(), "ran": False, "ts": None, "error": "",
                    "router_checks": [], "gaps": [], "clients": [],
                    "how": "Give Guardian a read-only UniFi API key (UNIFI_URL, UNIFI_API_KEY) to audit your router."
                           if not self.configured() else "Audit has not run yet."}
        r = row[0]
        clients = [{"mac": c["mac"], "name": c["name"] or None, "ssid": c["ssid"] or None,
                    "network": c["network"] or None, "guest": bool(c["is_guest"]), "wired": bool(c["wired"])}
                   for c in self.store.q("SELECT * FROM net_clients ORDER BY name, mac")]
        out = {"configured": bool(r["configured"]), "ran": True, "ts": r["ts"], "error": r["error"],
               "router_checks": json.loads(r["checks_json"] or "[]"), "gaps": json.loads(r["gaps_json"] or "[]"),
               "clients": clients}
        if not out["configured"]:
            out["how"] = "Give Guardian a read-only UniFi API key (UNIFI_URL, UNIFI_API_KEY) to audit your router."
        return out

    # ---------------------------------------------------------------- timer
    def start(self) -> None:
        import asyncio
        if self._task:
            return
        loop = asyncio.get_running_loop()
        self._task = loop.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        import asyncio
        await asyncio.sleep(20)
        while True:
            try:
                row = self.store.q("SELECT ts FROM net_audit WHERE id=1")
                due = (not row) or (int(self.now()) - row[0]["ts"] >= AUDIT_EVERY_S - 600)
                if due and self.configured():
                    await self.run()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("router audit loop failed")
            await asyncio.sleep(3600)


def _as_bool(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", "enabled"):
        return True
    if s in ("0", "false", "no", "off", "disabled"):
        return False
    return None


def _firmware_current(settings: dict):
    for key in ("firmware_current", "isUpToDate", "up_to_date"):
        if key in settings:
            return _as_bool(settings[key])
    for key in ("update_available", "firmware_update_available"):
        if key in settings:
            av = _as_bool(settings[key])
            return (not av) if av is not None else None
    return None


def _looks_iot(network: str) -> bool:
    n = (network or "").lower()
    return any(w in n for w in ("iot", "camera", "cam", "nvr"))


def _looks_camera(name: str) -> bool:
    n = (name or "").lower()
    return any(w in n for w in ("cam", "camera", "nvr", "doorbell", "ring", "wyze", "reolink", "hikvision",
                                "dahua", "amcrest", "lorex", "nest cam", "arlo"))


def summary(store, household: str) -> dict:
    row = store.q("SELECT configured, error, checks_json, gaps_json FROM net_audit WHERE id=1")
    if not row:
        return {"router": {"configured": NetAudit.configured(), "ran": False, "failing": 0, "gaps": 0}}
    checks = json.loads(row[0]["checks_json"] or "[]")
    gaps = json.loads(row[0]["gaps_json"] or "[]")
    return {"router": {"configured": bool(row[0]["configured"]), "ran": True,
                       "failing": sum(1 for c in checks if c["ok"] is False), "gaps": len(gaps)}}


def mount(r, deps: dict) -> NetAudit:
    store, require_auth, device_auth = deps["store"], deps["require_auth"], deps["device_auth"]
    audit = NetAudit(store, deps.get("notify"))
    either = device_or_admin(device_auth, require_auth)

    @r.get("/api/f/net/audit")
    async def net_audit(_: str | None = Depends(either)):
        return audit.status()

    @r.post("/api/f/net/audit/run")
    async def net_audit_run(_=Depends(require_auth)):
        return await audit.run()

    audit.routes = ["/api/f/net/audit", "/api/f/net/audit/run"]
    app = deps.get("app")
    if app is not None:
        try:
            app.state.net_audit = audit
        except Exception:  # noqa: BLE001
            pass
    return audit
