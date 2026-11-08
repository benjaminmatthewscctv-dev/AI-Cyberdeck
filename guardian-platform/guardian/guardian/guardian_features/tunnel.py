"""Home protection when away (Part 6): Guardian's own WireGuard tunnel on the home PC.

Away from home, the phone sends all of its traffic home through an encrypted WireGuard tunnel, so Guardian filters it
exactly as on the home Wi-Fi and it leaves through the home internet. The real WireGuard protocol and the official
WireGuard for Windows service carry the traffic; Guardian only manages keys, peers and the one config file it owns.
Everything that changes system security settings (the VPN service, IP forwarding, NAT, firewall) is done by the owner
running deploy/windows/setup-tunnel.ps1 elevated. Guardian never does those things itself.

Network plan
    subnet 10.66.66.0/24, the PC is 10.66.66.1, phones get 10.66.66.2 and up, UDP port 51820.
    Phone config: Address 10.66.66.N/32, DNS 10.66.66.1, AllowedIPs 0.0.0.0/0, ::/0, PersistentKeepalive 25,
    Endpoint <TUNNEL_ENDPOINT or the detected public IP>:51820.
    Each phone is also a named device in Guardian's devices table (kind "wireguard", its tunnel IP), so its lookups are
    attributed to "<phone name> (away)".

Files (DATA_DIR/tunnel)
    server.key          the server's private key (generated once, 0600)
    guardian-home.conf  [Interface] PrivateKey, Address 10.66.66.1/24, ListenPort 51820 + one [Peer] per phone.
                        The tunnel service reads it at start; changes are also applied live with wg.exe when present.

Routes
    POST   /api/f/tunnel/enroll            device   {public_key, name?}
           -> {address, dns, endpoint, server_public_key, preshared_key, allowed_ips, keepalive,
               home_networks: {lan_subnet, guardian_lan_ip, gateway_hint}, api_urls, local_endpoint, lan_ok,
               lan_ok_checked, name, ready, reason?}
           local_endpoint = "<guardian_lan_ip>:51820": at home the phone's "Local network mode" talks to the PC straight
           over the Wi-Fi with the same keys. lan_ok = the PC's firewall rule lets UDP 51820 in from the home network
           (read from Windows; lan_ok_checked false when it could not be read and lan_ok is assumed true).
           name defaults to the linked phone's token name + " (away)"; api_urls = [http://10.66.66.1:8080,
           http://<guardian_lan_ip>:8080] (Tailscale is off on the phone while the tunnel is up).
    GET    /api/f/tunnel/status            device or admin
           -> {ready, reason?, endpoint, endpoint_is_dns, port, service_installed, listening, local_endpoint, lan_ok,
               lan_ok_checked,
               me: {...} | null (device)  /  peers: [{id, name, address, last_handshake, rx, tx}] (admin)}
    DELETE /api/f/tunnel/me                device   -> {removed}
    DELETE /api/admin/tunnel/peers/{id}    admin    -> {removed: true}
    GET    /api/admin/tunnel/config-path   admin    -> {path}

Never logged or stored outside this module's table and the conf file: the private key and the preshared keys. The
phone keeps its own private key; only its public key is sent here.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, Depends, HTTPException
from fastapi.responses import JSONResponse

from ..wireguard import generate_keypair, generate_psk, public_from_private
from .common import device_or_admin

log = logging.getLogger("guardian.tunnel")

IFACE = "guardian-home"
SERVICE = f"WireGuardTunnel${IFACE}"
WG_DIR = Path(r"C:\Program Files\WireGuard")
WG_EXE = WG_DIR / "wg.exe"
SUBNET = ipaddress.ip_network("10.66.66.0/24")
SERVER_IP = "10.66.66.1"
PORT = 51820
KEEPALIVE = 25
ALLOWED_IPS = ["0.0.0.0/0", "::/0"]
IPIFY = "https://api.ipify.org"
# Free dynamic DNS that Guardian keeps current itself (no router setup): DUCKDNS_DOMAIN (the part before
# .duckdns.org) and DUCKDNS_TOKEN from duckdns.org. Updated every 5 minutes; the home address becomes <domain>.duckdns.org.
DUCKDNS_UPDATE = "https://www.duckdns.org/update"
DUCKDNS_EVERY_S = 300
IP_CACHE_S = 600
FW_RULE = "guardian-tunnel-udp"           # the inbound UDP 51820 rule setup-tunnel.ps1 creates ("Guardian tunnel")
FW_CACHE_S = 600
IP_FAIL_CACHE_S = 60
NAME_MAX = 60
SETUP_SCRIPT = r"deploy\windows\setup-tunnel.ps1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tunnel_peers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL UNIQUE,          -- feature-layer device id (token hash)
    name TEXT NOT NULL,                   -- "<phone name> (away)"
    public_key TEXT NOT NULL UNIQUE,
    psk TEXT NOT NULL,
    ip TEXT NOT NULL UNIQUE,
    guardian_device_id INTEGER,           -- row in Guardian's devices table (DNS attribution)
    created REAL NOT NULL,
    updated REAL NOT NULL
);
"""

_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".localdomain", ".home.arpa", ".localhost")
_state: dict[str, Any] = {}               # the mounted Tunnel, for quicksetup's checklist and summary()


# ---------------------------------------------------------------- validation
def validate_endpoint(value: str) -> str:
    """The cleaned home address (a host name or a public IP, no port), or ValueError with a plain reason. "" = clear."""
    v = (value or "").strip()
    if not v:
        return ""
    if "://" in v or "/" in v:
        raise ValueError("Type just the name, like home.example.ui.com, without http:// or anything after it.")
    if " " in v:
        raise ValueError("A home address has no spaces.")
    try:
        ip = ipaddress.ip_address(v.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise ValueError("That is a home-network address, so a phone away from home can't reach it. "
                             "Use your router's dynamic-DNS name or your home's public internet address.")
        return str(ip)
    if ":" in v:
        raise ValueError("Leave out the port. Guardian adds :51820 itself.")
    host = v.lower().rstrip(".")
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not all(_HOST_LABEL.match(p) for p in labels) or labels[-1].isdigit():
        raise ValueError("That doesn't look like an internet name. It should look like home.example.ui.com.")
    if host.endswith(_LOCAL_SUFFIXES):
        raise ValueError("That name only works inside the house. Use the dynamic-DNS name from your router instead.")
    return host


def valid_public_key(value: str) -> str:
    v = (value or "").strip()
    try:
        raw = base64.b64decode(v, validate=True)
    except (binascii.Error, ValueError):
        raw = b""
    if len(v) != 44 or len(raw) != 32:
        raise HTTPException(400, "The phone's tunnel key doesn't look right. Turn the switch off and on again.")
    return v


def clean_name(value: str) -> str:
    """One printable line: the name also goes into a comment in the conf file, so no line breaks or control chars."""
    v = "".join(c if c.isprintable() and c not in "#[]=" else " " for c in str(value or ""))
    return re.sub(r"\s+", " ", v).strip()[:NAME_MAX]


def _endpoint_text(host: str | None) -> str | None:
    if not host:
        return None
    return f"[{host}]:{PORT}" if ":" in host else f"{host}:{PORT}"


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- default system probes (all replaceable in tests)
def default_wg_runner(args: list[str]) -> tuple[int, str]:
    """Run wg.exe with an argument list (no shell). Returns (exit code, output)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run([str(WG_EXE), *args], capture_output=True, text=True, timeout=10, creationflags=flags)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, type(exc).__name__
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def default_service_probe() -> tuple[bool, bool]:
    """(installed, running) for the WireGuard tunnel service. Windows only."""
    if os.name != "nt":
        return False, False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(["sc.exe", "query", SERVICE], capture_output=True, text=True, timeout=5, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return False, False
    if p.returncode != 0:
        return False, False
    return True, "RUNNING" in (p.stdout or "")


def default_firewall_probe() -> str | None:
    """Read (never change) the "Guardian tunnel" firewall rule: "missing", or "<enabled>|<action>|<remote,addresses>".
    None when it can't be read (not Windows, PowerShell failed)."""
    if os.name != "nt":
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    script = (f"$r = Get-NetFirewallRule -Name '{FW_RULE}' -ErrorAction SilentlyContinue; "
              "if (-not $r) { 'missing' } else { $r = @($r)[0]; "
              "\"$($r.Enabled)|$($r.Action)|\" + ((($r | Get-NetFirewallAddressFilter).RemoteAddress) -join ',') }")
    try:
        p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=15, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (p.stdout or "").strip()
    return out if p.returncode == 0 and out else None


def firewall_allows_lan(info: str | None, lan_subnet: str) -> bool | None:
    """Does the firewall rule's text (default_firewall_probe) let UDP 51820 in from the home network? None = unknown."""
    if info is None:
        return None
    if info.strip().lower() == "missing":
        return False
    parts = info.strip().split("|", 2)
    if len(parts) != 3:
        return None
    enabled, action, remote = (x.strip() for x in parts)
    if enabled.lower() != "true" or action.lower() != "allow":
        return False
    try:
        lan = ipaddress.ip_network(lan_subnet, strict=False)
    except ValueError:
        return None
    for item in (x.strip() for x in remote.split(",")):
        if item.lower() in ("any", "localsubnet", "localsubnet4"):
            return True
        try:
            if "-" in item:
                lo, hi = (ipaddress.ip_address(x.strip()) for x in item.split("-", 1))
                if lo.version == lan.version and lo <= lan.network_address and lan.broadcast_address <= hi:
                    return True
            elif item:
                net = ipaddress.ip_network(item, strict=False)
                if net.version == lan.version and lan.subnet_of(net):
                    return True
        except ValueError:
            continue
    return False


async def default_ip_lookup() -> str | None:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            r = await c.get(IPIFY)
        return r.text.strip() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 - no internet is a result
        return None

async def default_ddns_fetch(url: str, params: dict) -> str:
    """One DuckDNS update call; returns the body ("OK" or "KO")."""
    import httpx
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(url, params=params)
        return r.text.strip()


def clean_duckdns_domain(value: str) -> str:
    """The name before .duckdns.org, lower-cased; ValueError with a plain reason when it can't be one."""
    v = (value or "").strip().lower()
    for suffix in (".duckdns.org", "duckdns.org"):
        if v.endswith(suffix):
            v = v[: -len(suffix)].rstrip(".")
    if v.startswith(("http://", "https://")):
        raise ValueError("Enter just the name you picked at duckdns.org, for example smith-home.")
    import re as _re
    if not _re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", v):
        raise ValueError("A DuckDNS name uses only letters, numbers and dashes, for example smith-home.")
    return v



# ---------------------------------------------------------------- the tunnel
class Tunnel:
    def __init__(self, store, directory: Path, settings: Any = None, guardian_db: Any = None, registry: Any = None,
                 linked_devices: Callable | None = None, app: Any = None):
        self.store, self.dir, self.settings = store, Path(directory), settings
        self.gdb, self.registry, self.linked_devices, self.app = guardian_db, registry, linked_devices, app
        # replaceable system probes (tests swap these; nothing here touches the network or the system by default
        # unless WireGuard is really installed)
        self.wg_exists: Callable[[], bool] = lambda: WG_EXE.exists()
        self.wg: Callable[[list[str]], tuple[int, str]] = default_wg_runner
        self.service_probe: Callable[[], tuple[bool, bool]] = default_service_probe
        self.ip_lookup: Callable[[], Any] = default_ip_lookup
        self.firewall_probe: Callable[[], str | None] = default_firewall_probe
        self._fw_cache: tuple[float, bool | None] | None = None
        self.env: Callable[[str], str] = lambda k: os.environ.get(k, "")
        self.now: Callable[[], float] = time.time
        self._ip_cache: tuple[float, str | None] | None = None
        self._file_lock = threading.Lock()
        self._lock = asyncio.Lock()
        self.last_apply_error: str | None = None
        self.ddns_fetch: Callable[[str, dict], Any] = default_ddns_fetch
        self.ddns_last: dict = {}                 # {"ts", "ok", "error"} of the last DuckDNS update
        self._ddns_task: asyncio.Task | None = None


    # ---- free home name (DuckDNS), kept current by Guardian itself
    def duckdns_domain(self) -> str | None:
        raw = (self.env("DUCKDNS_DOMAIN") or "").strip().strip('"')
        if not raw or not (self.env("DUCKDNS_TOKEN") or "").strip():
            return None
        try:
            return clean_duckdns_domain(raw)
        except ValueError:
            return None

    async def ddns_update(self) -> dict:
        """Tell DuckDNS this home's current internet address (DuckDNS takes it from the request itself)."""
        domain, token = self.duckdns_domain(), (self.env("DUCKDNS_TOKEN") or "").strip().strip('"')
        if not domain:
            return {}
        try:
            body = await asyncio.wait_for(self.ddns_fetch(DUCKDNS_UPDATE, {"domains": domain, "token": token, "ip": ""}), 15)
            ok = body == "OK"
            self.ddns_last = {"ts": int(self.now()), "ok": ok,
                              "error": None if ok else "DuckDNS refused the update: check the name and the token."}
        except Exception as exc:  # noqa: BLE001 - an update failure only delays the next try
            self.ddns_last = {"ts": int(self.now()), "ok": False, "error": f"DuckDNS could not be reached ({type(exc).__name__})."}
        if not self.ddns_last.get("ok"):
            log.warning("DuckDNS update failed: %s", self.ddns_last.get("error"))
        return self.ddns_last

    def start(self) -> None:
        async def loop():
            while True:
                if self.duckdns_domain():
                    await self.ddns_update()
                await asyncio.sleep(DUCKDNS_EVERY_S)
        try:
            self._ddns_task = asyncio.get_running_loop().create_task(loop())
        except RuntimeError:
            self._ddns_task = None

    async def stop(self) -> None:
        if self._ddns_task:
            self._ddns_task.cancel()
            self._ddns_task = None

    # ---- files
    @property
    def key_path(self) -> Path:
        return self.dir / "server.key"

    @property
    def conf_path(self) -> Path:
        return self.dir / f"{IFACE}.conf"

    def _write_private(self, path: Path, text: str) -> None:
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            for attempt in range(5):           # a virus scanner can hold the file for a moment on Windows
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.1)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def server_private(self) -> str:
        with self._file_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            if self.key_path.exists():
                priv = self.key_path.read_text(encoding="utf-8").strip()
                if priv:
                    return priv
            priv, _ = generate_keypair()
            self._write_private(self.key_path, priv + "\n")
            log.info("Home tunnel: created the server key")
            return priv

    def server_public(self) -> str:
        return public_from_private(self.server_private())

    def peers(self) -> list[dict]:
        return [dict(r) for r in self.store.q("SELECT * FROM tunnel_peers ORDER BY ip")]

    def render_conf(self) -> str:
        lines = ["# Written by Guardian (Home protection when away). Guardian rewrites this file when a phone",
                 "# is added or removed, so changes made by hand are replaced.",
                 "[Interface]", f"PrivateKey = {self.server_private()}", f"Address = {SERVER_IP}/{SUBNET.prefixlen}",
                 f"ListenPort = {PORT}"]
        for p in sorted(self.peers(), key=lambda p: ipaddress.ip_address(p["ip"])):
            lines += ["", "[Peer]", f"# {clean_name(p['name'])}", f"PublicKey = {p['public_key']}",
                      f"PresharedKey = {p['psk']}", f"AllowedIPs = {p['ip']}/32"]
        return "\n".join(lines) + "\n"

    def write_conf(self) -> Path:
        text = self.render_conf()
        with self._file_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._write_private(self.conf_path, text)
        return self.conf_path

    # ---- live apply (only when WireGuard for Windows is installed)
    async def _wg(self, *args: str) -> tuple[int, str]:
        return await asyncio.to_thread(self.wg, list(args))

    async def _live_add(self, public_key: str, psk: str, ip: str) -> bool:
        if not self.wg_exists():
            return False
        psk_file = self.dir / f".peer-{secrets.token_hex(6)}.psk"
        try:
            self._write_private(psk_file, psk + "\n")
            code, out = await self._wg("set", IFACE, "peer", public_key, "preshared-key", str(psk_file),
                                       "allowed-ips", f"{ip}/32")
        finally:
            try:
                psk_file.unlink()
            except OSError:
                pass
        if code != 0:
            self.last_apply_error = "The tunnel is not running, so the change applies when it next starts."
            log.info("Home tunnel: live add skipped (wg exit %s); the conf file has the peer", code)
            return False
        self.last_apply_error = None
        return True

    async def _live_remove(self, public_key: str) -> bool:
        if not self.wg_exists():
            return False
        code, _ = await self._wg("set", IFACE, "peer", public_key, "remove")
        return code == 0

    async def live_stats(self) -> tuple[bool, dict[str, dict]]:
        """(listening, public key -> {last_handshake, rx, tx}). Reads only handshakes and byte counts (no keys)."""
        if not self.wg_exists():
            return False, {}
        code, out = await self._wg("show", IFACE, "listen-port")
        listening = code == 0 and out.strip().isdigit() and int(out.strip()) == PORT
        if not listening:
            if "permission denied" in out.lower() or "access is denied" in out.lower():
                _, running = await asyncio.to_thread(self.service_probe)
                if running:
                    return True, {}
            return False, {}
        stats: dict[str, dict] = {}
        code, out = await self._wg("show", IFACE, "latest-handshakes")
        if code == 0:
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1].isdigit():
                    ts = int(parts[1])
                    stats.setdefault(parts[0], {})["last_handshake"] = ts or None
        code, out = await self._wg("show", IFACE, "transfer")
        if code == 0:
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    st = stats.setdefault(parts[0], {})
                    st["rx"], st["tx"] = int(parts[1]), int(parts[2])
        return True, stats

    # ---- home network facts
    def lan_subnet(self) -> str:
        raw = str(getattr(self.settings, "lan_subnets", "") or "192.168.1.0/24")
        return next((p.strip() for p in raw.split(",") if p.strip()), "192.168.1.0/24")

    def home_networks(self) -> dict:
        try:
            net = ipaddress.ip_network(self.lan_subnet(), strict=False)
        except ValueError:
            net = ipaddress.ip_network("192.168.1.0/24")
        lan_ip = None
        for b in list(getattr(self.settings, "dns_binds", None) or []) + [str(getattr(self.settings, "dns_bind", "") or "")]:
            try:
                if ipaddress.ip_address(b.strip()) in net:
                    lan_ip = b.strip()
                    break
            except ValueError:
                continue
        return {"lan_subnet": str(net), "guardian_lan_ip": lan_ip, "gateway_hint": str(next(net.hosts()))}

    def api_urls(self, nets: dict | None = None) -> list[str]:
        """Where the app reaches Guardian while the tunnel is up (the phone's Tailscale is off then: Android allows one
        VPN at a time). The tunnel address first, then the PC's home-network address."""
        port = int(getattr(self.settings, "api_port", 8080) or 8080)
        nets = nets or self.home_networks()
        urls = [f"http://{SERVER_IP}:{port}"]
        if nets.get("guardian_lan_ip"):
            urls.append(f"http://{nets['guardian_lan_ip']}:{port}")
        return urls

    def local_endpoint(self, nets: dict | None = None) -> str | None:
        """Where the phone reaches the tunnel straight over the home Wi-Fi ("Local network mode")."""
        ip = (nets or self.home_networks()).get("guardian_lan_ip")
        return f"{ip}:{PORT}" if ip else None

    async def lan_check(self, nets: dict | None = None) -> tuple[bool, bool]:
        """(lan_ok, checked): does the PC's firewall let UDP 51820 in from the home network? Read from Windows, cached
        10 minutes; when it can't be read (not Windows, PowerShell failed) it is assumed true and checked is False."""
        nets = nets or self.home_networks()
        if not nets.get("guardian_lan_ip"):
            return False, True
        now = self.now()
        if self._fw_cache and now < self._fw_cache[0]:
            found = self._fw_cache[1]
        else:
            try:
                info = await asyncio.wait_for(asyncio.to_thread(self.firewall_probe), 20)
            except Exception:  # noqa: BLE001
                info = None
            found = firewall_allows_lan(info, nets["lan_subnet"])
            self._fw_cache = (now + FW_CACHE_S, found)
        return (True, False) if found is None else (found, True)

    def _local_view(self, nets: dict, lan: tuple[bool, bool]) -> dict:
        return {"local_endpoint": self.local_endpoint(nets), "lan_ok": lan[0], "lan_ok_checked": lan[1]}

    async def endpoint(self) -> tuple[str | None, str]:
        """(host, source) where source is "setting", "detected" or "none"."""
        raw = (self.env("TUNNEL_ENDPOINT") or "").strip().strip('"')
        if raw:
            try:
                return validate_endpoint(raw), "setting"
            except ValueError:
                log.warning("TUNNEL_ENDPOINT is not a usable home address; falling back to the detected address")
        duck = self.duckdns_domain()
        if duck:
            return f"{duck}.duckdns.org", "duckdns"
        if getattr(self.settings, "offline", False):
            return None, "none"
        now = self.now()
        if self._ip_cache and now < self._ip_cache[0]:
            ip = self._ip_cache[1]
        else:
            try:
                found = await asyncio.wait_for(self.ip_lookup(), 6)
            except Exception:  # noqa: BLE001
                found = None
            try:
                ip = validate_endpoint(str(found or "")) if found else None
                ip = ip if ip and _is_ip(ip) else None
            except ValueError:
                ip = None
            self._ip_cache = (now + (IP_CACHE_S if ip else IP_FAIL_CACHE_S), ip)
        return (ip, "detected") if ip else (None, "none")

    def dns_answering(self) -> bool | None:
        """Is Guardian's resolver answering on 10.66.66.1? None when the DNS filter isn't in this process."""
        h = getattr(getattr(self.app, "state", None), "dns_handler", None)
        live = getattr(h, "listeners", None) if h is not None else None
        if not isinstance(live, dict):
            return None
        return bool(live.get(f"{SERVER_IP}:53"))

    async def readiness(self) -> dict:
        """Every fact the status route and the Quick setup item need, with the first missing step in plain words."""
        out: dict[str, Any] = {"installed": self.wg_exists(), "service_installed": False, "service_running": False,
                               "listening": False, "stats": {}, "endpoint": None, "source": "none",
                               "dns": None, "step": None, "reason": None, "action": None}
        if not out["installed"]:
            out["step"] = "install"
            out["reason"] = ("Home protection when away is not set up on the home PC yet. On the PC, run "
                             f"{SETUP_SCRIPT} as administrator. It installs WireGuard and the home tunnel.")
            return out
        installed, running = await asyncio.to_thread(self.service_probe)
        out["service_installed"], out["service_running"] = installed, running
        if not installed:
            out["step"] = "script"
            out["reason"] = ("WireGuard is installed, but the setup script has not been run yet. On the home PC, run "
                             f"{SETUP_SCRIPT} as administrator.")
            return out
        out["listening"], out["stats"] = await self.live_stats()
        if not out["listening"]:
            out["step"] = "service"
            out["reason"] = ("The home tunnel is installed but not running. Run the setup script again on the home PC, "
                             "or restart the PC.")
            return out
        out["dns"] = self.dns_answering()
        if out["dns"] is False:
            h = getattr(getattr(self.app, "state", None), "dns_handler", None)
            known = f"{SERVER_IP}:53" in (getattr(h, "listeners", None) or {})
            out["step"] = "dns"
            if known:
                out["reason"] = f"The tunnel is running, but Guardian is not answering on {SERVER_IP} yet. Restart Guardian."
                out["action"] = {"kind": "restart", "label": "Restart Guardian"}
            else:
                out["reason"] = (f"The tunnel is running, but Guardian is not listening on {SERVER_IP}. Run the setup "
                                 "script again on the home PC; it adds that address to Guardian's settings.")
            return out
        out["endpoint"], out["source"] = await self.endpoint()
        if not out["endpoint"]:
            out["step"] = "endpoint"
            out["reason"] = ("Guardian doesn't know your home address on the internet yet. The easiest fix: make a free name at duckdns.org and enter it and its token in Quick setup, under Settings and keys (DuckDNS); Guardian keeps it up to date.")
            out["action"] = {"kind": "settings", "key": "DUCKDNS_DOMAIN", "label": "Add a free home name"}
            return out
        return out

    def _phone_name(self, device: str) -> str:
        if self.linked_devices:
            try:
                for d in self.linked_devices("home") or []:
                    if str(d.get("device")) == device and d.get("name"):
                        return clean_name(d["name"])
            except Exception:  # noqa: BLE001
                pass
        return ""

    def _next_ip(self) -> str:
        """The lowest free tunnel address: not the PC's, not another phone's, not any device Guardian already knows."""
        used = {SERVER_IP} | {r["ip"] for r in self.store.q("SELECT ip FROM tunnel_peers")}
        if self.gdb is not None:
            used |= {d["ip"] for d in self.gdb.list_devices()}
        for host in SUBNET.hosts():
            if str(host) not in used:
                return str(host)
        raise HTTPException(409, "There is no room for another phone on the home tunnel. Remove a phone first.")

    def _register_device(self, name: str, ip: str, public_key: str, psk: str, old_id: int | None) -> int | None:
        """Keep a row in Guardian's devices table so DNS lookups from the tunnel IP are attributed to this phone."""
        db = self.gdb
        if db is None:
            return None
        row = db.get_device(old_id) if old_id else None
        if row is None or row.get("ip") != ip:
            row = db.row("SELECT * FROM devices WHERE ip=?", (ip,))
        if row is not None and row.get("kind") == "wireguard":
            db.update_device(row["id"], name=name)
            db.run("UPDATE devices SET wg_public_key=?, wg_psk=?, tunnel='full' WHERE id=?", (public_key, psk, row["id"]))
            device_id = row["id"]
        else:
            device_id = db.add_device(name, ip, "wireguard", getattr(self.settings, "default_device_mode", "standard")
                                      or "standard", "full", public_key, psk)
        if old_id and old_id != device_id and db.get_device(old_id):
            db.delete_device(old_id)
        return device_id

    def _reload(self) -> None:
        if self.registry is not None:
            try:
                self.registry.reload()
            except Exception:  # noqa: BLE001
                log.exception("Home tunnel: device registry reload failed")

    async def enroll(self, device: str, public_key: str, name: str | None) -> dict:
        public_key = valid_public_key(public_key)
        async with self._lock:
            if public_key == self.server_public():
                raise HTTPException(400, "The phone's tunnel key doesn't look right. Turn the switch off and on again.")
            clash = self.store.q("SELECT device FROM tunnel_peers WHERE public_key=? AND device<>?", (public_key, device))
            if clash:
                stale_dev = str(clash[0]["device"])
                active_devs = {str(d.get("device")) for d in (self.linked_devices("home") or [])} if self.linked_devices else set()
                if stale_dev in active_devs:
                    raise HTTPException(409, "Another phone is already using that tunnel key.")
                self.store.x("DELETE FROM tunnel_peers WHERE device=?", (stale_dev,))
            existing = self.store.q("SELECT * FROM tunnel_peers WHERE device=?", (device,))
            old = dict(existing[0]) if existing else None
            base = clean_name(name or "") or self._phone_name(device) or "Phone"
            label = clean_name(base if base.endswith("(away)") else f"{base} (away)")
            ip = old["ip"] if old else self._next_ip()
            psk = old["psk"] if (old and old.get("public_key") == public_key and old.get("psk")) else generate_psk()
            now = self.now()
            gid = self._register_device(label, ip, public_key, psk, old["guardian_device_id"] if old else None)
            if old:
                self.store.x("UPDATE tunnel_peers SET name=?, public_key=?, psk=?, ip=?, guardian_device_id=?, updated=? "
                             "WHERE device=?", (label, public_key, psk, ip, gid, now, device))
            else:
                self.store.x("INSERT INTO tunnel_peers(device,name,public_key,psk,ip,guardian_device_id,created,updated) "
                             "VALUES(?,?,?,?,?,?,?,?)", (device, label, public_key, psk, ip, gid, now, now))
            self.write_conf()
            if old and old["public_key"] != public_key:
                await self._live_remove(old["public_key"])
            await self._live_add(public_key, psk, ip)
            self._reload()
            log.info("Home tunnel: %s phone %s at %s", "re-enrolled" if old else "enrolled", label, ip)
        r = await self.readiness()
        if r["endpoint"] is None and r["step"] not in (None, "endpoint"):
            r["endpoint"], r["source"] = await self.endpoint()
        nets = self.home_networks()
        out = {"address": f"{ip}/32", "dns": SERVER_IP, "endpoint": _endpoint_text(r["endpoint"]),
               "server_public_key": self.server_public(), "preshared_key": psk, "allowed_ips": list(ALLOWED_IPS),
               "keepalive": KEEPALIVE, "home_networks": nets, "api_urls": self.api_urls(nets), "name": label,
               "ready": r["step"] is None, **self._local_view(nets, await self.lan_check(nets))}
        if r["reason"]:
            out["reason"] = r["reason"]
        return out

    async def remove(self, *, device: str | None = None, peer_id: int | None = None) -> bool:
        async with self._lock:
            if device is not None:
                rows = self.store.q("SELECT * FROM tunnel_peers WHERE device=?", (device,))
            else:
                rows = self.store.q("SELECT * FROM tunnel_peers WHERE id=?", (peer_id,))
            if not rows:
                return False
            p = dict(rows[0])
            self.store.x("DELETE FROM tunnel_peers WHERE id=?", (p["id"],))
            if self.gdb is not None and p.get("guardian_device_id") and self.gdb.get_device(p["guardian_device_id"]):
                self.gdb.delete_device(p["guardian_device_id"])
            self.write_conf()
            await self._live_remove(p["public_key"])
            self._reload()
            log.info("Home tunnel: removed phone %s", p["name"])
            return True

    def _peer_view(self, p: dict, stats: dict) -> dict:
        st = stats.get(p["public_key"], {})
        return {"id": p["id"], "name": p["name"], "address": f"{p['ip']}/32",
                "last_handshake": st.get("last_handshake"), "rx": st.get("rx", 0), "tx": st.get("tx", 0)}

    async def status(self, device: str | None) -> dict:
        r = await self.readiness()
        if r["endpoint"] is None and r["step"] not in (None, "endpoint"):
            r["endpoint"], r["source"] = await self.endpoint()
        host = r["endpoint"]
        out: dict[str, Any] = {"ready": r["step"] is None, "endpoint": _endpoint_text(host),
                               "endpoint_is_dns": bool(host) and not _is_ip(host), "port": PORT,
                               "service_installed": r["service_installed"], "listening": r["listening"]}
        nets = self.home_networks()
        out.update(self._local_view(nets, await self.lan_check(nets)))
        if r["reason"]:
            out["reason"] = r["reason"]
        peers = self.peers()
        if device is None:
            out["peers"] = [self._peer_view(p, r["stats"]) for p in peers]
        else:
            mine = next((p for p in peers if p["device"] == device), None)
            out["me"] = self._peer_view(mine, r["stats"]) if mine else None
        return out

    async def quick_item(self) -> dict:
        """The Quick setup checklist item "Home protection when away", with the precise missing step."""
        base = {"id": "tunnel", "title": "Home protection when away"}
        try:
            r = await self.readiness()
        except Exception:  # noqa: BLE001 - one item must never break the checklist
            log.exception("Home tunnel: readiness check failed")
            return {**base, "ok": None, "detail": "The home tunnel could not be checked right now."}
        peers = self.peers()
        n = len(peers)
        phones = f"{n} phone{'s' if n != 1 else ''}"
        if r["step"] == "install" and not n:
            return {**base, "ok": None, "detail": "Not set up (optional). " + r["reason"]}
        if r["step"] is not None:
            item = {**base, "ok": False, "detail": r["reason"] + (f" {phones} set up so far." if n else "")}
            if r["action"]:
                item["action"] = r["action"]
            return item
        shakes = [s.get("last_handshake") for s in (r["stats"].get(p["public_key"], {}) for p in peers)]
        seen = [t for t in shakes if t]
        warn = ""
        action = None
        if r["source"] == "detected":
            warn = (f" Phones use your home's current internet address ({r['endpoint']}), which can change. Add your "
                    "router's dynamic-DNS name as the home address so phones keep finding home.")
            action = {"kind": "settings", "key": "TUNNEL_ENDPOINT", "label": "Add the home address"}
        if n and not seen:
            item = {**base, "ok": False,
                    "detail": (f"{phones} set up, but none has reached home yet. On the router, forward UDP port {PORT} "
                               "to this PC (UniFi: Settings, Routing, Port Forwarding)." + warn)}
        elif n:
            ago = _ago(self.now() - max(seen))
            item = {**base, "ok": True, "detail": f"Ready. {phones} set up; the latest connection was {ago}." + warn}
        else:
            item = {**base, "ok": True,
                    "detail": "Ready on the PC. Turn on Home protection when away in the app on a phone." + warn}
        if action:
            item["action"] = action
        return item


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 120:
        return "just now"
    if s < 3600:
        return f"{s // 60} minutes ago"
    if s < 86400:
        h = s // 3600
        return f"{h} hour{'s' if h != 1 else ''} ago"
    d = s // 86400
    return f"{d} day{'s' if d != 1 else ''} ago"


# ---------------------------------------------------------------- mount / summary
def _directory(deps: dict) -> Path:
    if deps.get("tunnel_dir"):
        return Path(deps["tunnel_dir"])
    s = deps.get("settings")
    data_dir = getattr(s, "data_dir", None) or os.environ.get("DATA_DIR") or "data"
    return Path(str(data_dir)) / "tunnel"


def mount(r, deps: dict) -> Tunnel:
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    t = Tunnel(store, _directory(deps), settings=deps.get("settings"), guardian_db=deps.get("guardian_db"),
               registry=deps.get("registry"), linked_devices=deps.get("linked_devices"), app=deps.get("app"))
    either = device_or_admin(device_auth, require_auth)

    @r.post("/api/f/tunnel/enroll")
    async def tunnel_enroll(body: dict = Body(...), device: str = Depends(device_auth)):
        name = body.get("name")
        out = await t.enroll(str(device), str(body.get("public_key") or ""), str(name) if name else None)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    @r.get("/api/f/tunnel/status")
    async def tunnel_status(device: str | None = Depends(either)):
        return await t.status(device)

    @r.delete("/api/f/tunnel/me")
    async def tunnel_remove_me(device: str = Depends(device_auth)):
        return {"removed": await t.remove(device=str(device))}

    @r.delete("/api/admin/tunnel/peers/{peer_id}")
    async def tunnel_remove_peer(peer_id: int, _: Any = Depends(require_auth)):
        if not await t.remove(peer_id=peer_id):
            raise HTTPException(404, "That phone is not on the home tunnel.")
        return {"removed": True}

    @r.get("/api/admin/tunnel/config-path")
    async def tunnel_config_path(_: Any = Depends(require_auth)):
        return {"path": str(t.write_conf().resolve())}

    _state["tunnel"], _state["store"] = t, store
    app = deps.get("app")
    if app is not None:
        try:
            app.state.tunnel = t
        except Exception:  # noqa: BLE001
            pass
    return None                                    # no background timer


def summary(store, household: str) -> dict:
    try:
        n = store.q("SELECT COUNT(*) AS n FROM tunnel_peers")[0]["n"]
    except Exception:  # noqa: BLE001
        n = 0
    return {"phones": n}
