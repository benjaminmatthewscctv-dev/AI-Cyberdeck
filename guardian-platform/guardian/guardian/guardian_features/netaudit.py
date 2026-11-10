"""Router audit (area 1, #16/#17): a read-only look at the home router through the UniFi API.

Guardian never changes a router setting and never scans. When the household runs a UniFi gateway it can
give Guardian a read-only API key (env UNIFI_URL, UNIFI_API_KEY). Once a week Guardian reads:

  * the client list (which SSID / network each device is on, by MAC), so the devices screen can say
    "this camera is on the main network — move it to the IoT/guest network"
  * the site and network settings, and turns them into plain-English checks:
        guest_isolation_on   guests cannot reach the cameras and PCs
        upnp_off             apps cannot open holes in the router by themselves
        wan_admin_off        the router's settings page is not reachable from the internet
        firmware_current     the router is running the latest firmware
        no_iot_port_forwards nothing is forwarding the internet straight to a camera / NVR
        dns_backup           (when the router reports its DHCP DNS) the home's DNS has a working backup, so the
                             internet keeps working when the Guardian PC is off
A setting the router does not report is shown as "not reported", never guessed.

Unconfigured (no key) is not a failure: the status simply says router auditing is not set up and how to
set it up. Every HTTP call goes through an injectable client factory so the tests use a fake.

    GET  /api/f/net/audit        admin session (or linked device) -> last audit + checks + client list
    POST /api/f/net/audit/run    admin -> read the router now (no-op when unconfigured)

Module name for AREA_MODULES: "netaudit".
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import socket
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
# The backup for the router's DHCP DNS 2 is the ROUTER ITSELF (a private address), with the router's own internet DNS
# set to Quad9: devices that fall back while the Guardian PC is off still get Quad9's blocking of known malicious
# domains. A public resolver must not be handed out directly as DNS 2: Android's default "Private DNS: Automatic"
# upgrades to encrypted DNS with any listed server that offers it (Quad9, Cloudflare, Google all do; Guardian and a
# home router don't), and then sends EVERY lookup there, skipping Guardian (seen on the owner's phone, 2026-11-09).
BACKUP_DNS = "9.9.9.9"
BACKUP_DNS_2 = "149.112.112.112"


def _public(ip: str) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_global
    except ValueError:
        return False


def _unifi_env() -> tuple[str, str, str]:
    url = (os.environ.get("UNIFI_URL") or "").strip().rstrip("/")
    key = (os.environ.get("UNIFI_API_KEY") or "").strip()
    site = (os.environ.get("UNIFI_SITE") or "default").strip()
    return url, key, site


def _check(cid: str, ok: bool | None, why: str, fix: str) -> dict:
    return {"id": cid, "ok": ok, "why": why, "fix": fix}


def build_checks(settings: dict, port_forwards: list[dict], guardian_ips: set[str] | frozenset = frozenset(),
                 dead_dns: set[str] | frozenset = frozenset()) -> list[dict]:
    """Turn the router's settings into plain-English checks. `settings` and `port_forwards` are the normalised
    shapes read from the UniFi API (see NetAudit._read); a setting the router did not report is ok=None.
    `guardian_ips` are this Guardian PC's own addresses and `dead_dns` the DHCP DNS servers that did not answer."""
    checks: list[dict] = []

    guest_iso = settings.get("guest_isolation")
    checks.append(_check(
        "guest_isolation_on", guest_iso,
        "Guest Wi-Fi is kept away from your cameras and computers." if guest_iso else
        ("Guests on the guest Wi-Fi can reach your cameras and computers." if guest_iso is False else
         "The router did not report guest isolation (or there is no guest network)."),
        "" if guest_iso is not False else "In the router app, turn on Guest Network isolation."))

    upnp = settings.get("upnp")
    checks.append(_check(
        "upnp_off", None if upnp is None else upnp is False,
        "Apps cannot open holes in your router by themselves (UPnP is off)." if upnp is False else
        ("UPnP is on, so any app or device can open your router to the internet." if upnp else
         "The router did not report whether UPnP is on."),
        "" if upnp is not True else "In the router app, turn off UPnP unless a game console needs it."))

    wan_admin = settings.get("wan_admin")
    checks.append(_check(
        "wan_admin_off", None if wan_admin is None else wan_admin is False,
        "The router's settings page cannot be opened from the internet." if wan_admin is False else
        ("The router's settings page can be reached from the internet, which is risky." if wan_admin else
         "The router did not report whether its settings page can be reached from the internet."),
        "" if wan_admin is not True else "In the router app, turn off remote/WAN administration."))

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

    dhcp = settings.get("dhcp_dns")
    if dhcp is not None:
        checks.append(dns_backup_check(dhcp, set(guardian_ips), set(dead_dns)))
    return checks


def dns_backup_check(dhcp: list[dict], guardian_ips: set[str], dead: set[str]) -> dict:
    """Does every network that sends its DNS to Guardian also hand out a working second server? Without one,
    the whole home loses the internet (names stop resolving) whenever the Guardian PC is off or restarting."""
    stuck, dead_seen, skipped = [], set(), []
    for n in dhcp:
        servers = [x for x in (n.get("servers") or []) if x]
        if not any(x in guardian_ips for x in servers):
            continue                                    # this network doesn't use Guardian for DNS
        dead_seen |= {x for x in servers if x in dead}
        if not [x for x in servers if x not in guardian_ips and x not in dead]:
            stuck.append(n.get("network") or "your network")
        public = [x for x in servers if x not in guardian_ips and _public(x)]
        if public:
            skipped.append((n.get("network") or "your network", public))
    gip = sorted(guardian_ips)[0] if guardian_ips else "this PC's address"
    dead_txt = (" " + ", ".join(sorted(dead_seen)) + " no longer answers; remove it.") if dead_seen else ""
    if stuck:
        return _check(
            "dns_backup", False,
            f"If the Guardian PC is off, devices on {', '.join(stuck)} can't open any website: the router hands "
            f"out only Guardian for DNS.{dead_txt}",
            f"In the UniFi app: Settings > Networks > {stuck[0]} > DHCP > DNS Server > Manual: DNS 1 = {gip}, "
            "DNS 2 = the router's own address (usually 192.168.1.1). Then Settings > Internet > your connection > "
            f"DNS Server: {BACKUP_DNS} and {BACKUP_DNS_2} (Quad9, which also blocks known malicious sites). Devices "
            "pick it up as they reconnect.")
    if skipped:
        net, public = skipped[0]
        return _check(
            "dns_backup", False,
            f"Android phones on {net} skip Guardian: the router also hands out {', '.join(public)}, which offers "
            "encrypted DNS, and Android prefers that and sends every lookup there. Other devices are filtered."
            + dead_txt,
            f"In the UniFi app: Settings > Networks > {net} > DHCP > DNS Server: keep DNS 1 = {gip} and change DNS 2 "
            "to the router's own address (usually 192.168.1.1). Then Settings > Internet > your connection > DNS "
            f"Server: {BACKUP_DNS} and {BACKUP_DNS_2} (Quad9), so the internet still works, with Quad9's blocking, "
            "when the Guardian PC is off.")
    return _check("dns_backup", True,
                  "Home DNS has a backup, so the internet keeps working when the Guardian PC is off." + dead_txt,
                  "")


class NetAudit:
    def __init__(self, store, notify=None, client_factory: Callable[[], httpx.AsyncClient] | None = None,
                 now=time.time):
        self.store, self.notify, self.now = store, notify, now
        store.ensure(SCHEMA)
        self.client_factory = client_factory or self._default_client
        self._task = None

    @staticmethod
    def _default_client() -> httpx.AsyncClient:
        url, _, _ = _unifi_env()
        private_lan = any(p in url for p in ("//192.168.", "//10.", "//172.", "//127."))
        return httpx.AsyncClient(timeout=TIMEOUT_S, verify=not private_lan)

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

    async def _read_classic(self, client: httpx.AsyncClient, url: str, key: str, site: str) -> tuple[list, dict]:
        """Fallback for UniFi OS gateways without the integration API (/proxy/network/api/s/<site>/...). Read only,
        like everything here: settings the classic API does not expose (remote admin, firmware) stay unreported."""
        base = f"/proxy/network/api/s/{site}"
        sta_raw = await self._api(client, url, key, f"{base}/stat/sta")
        net_raw = await self._api(client, url, key, f"{base}/rest/networkconf")
        pf_raw = await self._api(client, url, key, f"{base}/rest/portforward")
        clients = sta_raw.get("data", []) if isinstance(sta_raw, dict) else []
        nets = [n for n in (net_raw.get("data", []) if isinstance(net_raw, dict) else []) if isinstance(n, dict)]
        pfs = pf_raw.get("data", []) if isinstance(pf_raw, dict) else []
        upnp_on = any(bool(n.get("upnp_lan_enabled")) for n in nets) if nets else None
        # UniFi isolates guest-purpose networks by design; with no guest network there is nothing to judge.
        guest_iso = True if any(n.get("purpose") == "guest" for n in nets) else None
        settings = {
            "guest_network_isolation": guest_iso,
            "upnp_enabled": upnp_on,
            "port_forwards": pfs,
            "dhcp_dns": _dhcp_dns(nets),
        }
        return clients, settings

    async def _read(self) -> dict:
        """Read the UniFi API and return {settings, port_forwards, clients}. Normalised shapes only."""
        url, key, site = _unifi_env()
        base = f"/proxy/network/integration/v1/sites/{site}"
        async with self.client_factory() as client:
            try:
                clients_raw = await self._api(client, url, key, f"{base}/clients")
                settings_raw = await self._api(client, url, key, f"{base}/settings")
                clients = clients_raw.get("data", clients_raw) if isinstance(clients_raw, dict) else clients_raw
                settings = settings_raw.get("data", settings_raw) if isinstance(settings_raw, dict) else settings_raw
            except httpx.HTTPError:
                clients, settings = await self._read_classic(client, url, key, site)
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
            "dhcp_dns": settings.get("dhcp_dns") if isinstance(settings.get("dhcp_dns"), list) else None,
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
        dhcp = data["settings"].get("dhcp_dns")
        dead = await self._dead_dns(dhcp) if dhcp else set()
        checks = build_checks(data["settings"], data["port_forwards"], guardian_ips(), dead)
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

    async def _dead_dns(self, dhcp: list[dict]) -> set[str]:
        """Home-network DNS servers handed out by DHCP that don't answer (e.g. a retired node). Public ones are
        not probed."""
        servers = {x for n in dhcp for x in (n.get("servers") or []) if x and _private(x)}
        alive = await asyncio.gather(*(asyncio.to_thread(dns_answers, x) for x in servers))
        return {x for x, ok in zip(servers, alive) if not ok}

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


def _dhcp_dns(nets: list[dict]) -> list[dict] | None:
    """[{network, servers}] for each LAN with a DHCP server. "Auto" DNS means the router itself, listed as the
    network's gateway address."""
    out = []
    for n in nets:
        if n.get("purpose") not in (None, "corporate") or n.get("dhcpd_enabled") is False:
            continue
        if n.get("dhcpd_dns_enabled"):
            servers = [str(n.get(f"dhcpd_dns_{i}") or "").strip() for i in range(1, 5)]
        else:
            servers = [str(n.get("dhcpd_gateway") or n.get("ip_subnet") or "").split("/")[0].strip()]
        out.append({"network": str(n.get("name") or ""), "servers": [x for x in servers if x]})
    return out or None


def _private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def guardian_ips() -> set[str]:
    """This PC's own IPv4 addresses (plus GUARDIAN_LAN_IP if set): what the router's DHCP DNS should point at."""
    ips = {x.strip() for x in (os.environ.get("GUARDIAN_LAN_IP") or "").split(",") if x.strip()}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return {x for x in ips if not x.startswith("127.")}


def dns_answers(server: str, timeout: float = 1.5) -> bool:
    """One plain DNS query (A example.com) to `server`; True if anything comes back."""
    try:
        from dnslib import DNSRecord
        DNSRecord.question("example.com").send(server, 53, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 - timeout, refused, unreachable
        return False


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
