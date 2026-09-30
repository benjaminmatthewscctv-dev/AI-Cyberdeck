"""WireGuard server for remote devices.

Each phone/laptop gets its own peer and a fixed tunnel address, which is also how the resolver
knows which device a lookup came from. Three tunnel modes:

  dns_only  Only DNS lookups go through home. Lightest on battery and data. Protection only.
  lan       DNS plus access to your home network (printers, NAS, the robot, this dashboard).
  full      All traffic goes through home. Use on untrusted public Wi-Fi.

The server enforces the mode too, so a dns_only phone can't reach the LAN even if its config
is edited.
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import time
from pathlib import Path

import qrcode
import qrcode.image.svg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

log = logging.getLogger("guardian.wireguard")
TUNNEL_MODES = ("dns_only", "lan", "full")
CHAIN = "GUARDIAN_FWD"


def generate_keypair() -> tuple[str, str]:
    key = X25519PrivateKey.generate()
    raw = serialization.Encoding.Raw
    priv = key.private_bytes(raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = key.public_key().public_bytes(raw, serialization.PublicFormat.Raw)
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


def public_from_private(priv_b64: str) -> str:
    key = X25519PrivateKey.from_private_bytes(base64.b64decode(priv_b64))
    raw = serialization.Encoding.Raw
    return base64.b64encode(key.public_key().public_bytes(raw, serialization.PublicFormat.Raw)).decode()


def generate_psk() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def qr_svg(text: str) -> str:
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    return img.to_string(encoding="unicode")


class WireGuardManager:
    def __init__(self, settings, db):
        self.s, self.db = settings, db
        self.dir = Path(settings.data_dir) / "wireguard"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.active = False  # True once the interface is really up
        self.status_message = "Not started"

        priv = db.kv_get("wg_server_private")
        if not priv:
            priv, _ = generate_keypair()
            db.kv_set("wg_server_private", priv)
        self.server_private = priv
        self.server_public = public_from_private(priv)

    # -- shell helpers --------------------------------------------------
    async def _run(self, *cmd: str, check: bool = True) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        text = out.decode(errors="replace").strip()
        if check and proc.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)}: {text}")
        return proc.returncode, text

    async def _ensure_rule(self, *rule: str, table: str | None = None) -> None:
        base = ["iptables"] + (["-t", table] if table else [])
        code, _ = await self._run(*base, "-C", *rule, check=False)
        if code != 0:
            await self._run(*base, "-A", *rule)

    # -- lifecycle ------------------------------------------------------
    async def setup(self) -> None:
        if not self.s.wg_enabled:
            self.status_message = "Remote access is turned off (WG_ENABLED=false)"
            return
        iface = self.s.wg_interface
        net = ipaddress.ip_network(self.s.wg_subnet, strict=False)
        key_file = self.dir / "server.key"
        key_file.write_text(self.server_private)
        key_file.chmod(0o600)
        try:
            code, _ = await self._run("ip", "link", "show", iface, check=False)
            if code != 0:
                await self._run("ip", "link", "add", "dev", iface, "type", "wireguard")
            await self._run("ip", "address", "replace", f"{self.s.wg_server_ip}/{net.prefixlen}", "dev", iface)
            await self._run("wg", "set", iface, "listen-port", str(self.s.wg_port), "private-key", str(key_file))
            await self._run("ip", "link", "set", "mtu", str(self.s.wg_mtu), "up", "dev", iface)
            await self._ensure_rule("POSTROUTING", "-s", str(net), "!", "-o", iface, "-j", "MASQUERADE",
                                    table="nat")
            await self._run("iptables", "-N", CHAIN, check=False)
            code, _ = await self._run("iptables", "-C", "FORWARD", "-i", iface, "-j", CHAIN, check=False)
            if code != 0:
                await self._run("iptables", "-I", "FORWARD", "1", "-i", iface, "-j", CHAIN)
            for peer in self.db.wireguard_peers():
                await self._add_peer_to_interface(peer["wg_public_key"], peer["wg_psk"], peer["ip"])
            await self.apply_firewall()
            self.active = True
            self.status_message = f"Listening on UDP {self.s.wg_port}"
            log.info("WireGuard up on %s (%s)", iface, self.s.wg_server_ip)
        except (RuntimeError, FileNotFoundError) as exc:
            self.status_message = f"Remote access unavailable: {exc}"
            log.warning("WireGuard setup failed; configs can still be created. %s", exc)

    async def _add_peer_to_interface(self, pub: str, psk: str, ip: str) -> None:
        psk_file = self.dir / "peer.psk"
        psk_file.write_text(psk)
        psk_file.chmod(0o600)
        try:
            await self._run("wg", "set", self.s.wg_interface, "peer", pub, "preshared-key", str(psk_file),
                            "allowed-ips", f"{ip}/32")
        finally:
            psk_file.unlink(missing_ok=True)

    async def apply_firewall(self) -> None:
        """Rebuild the per-device forwarding rules from the database."""
        await self._run("iptables", "-F", CHAIN)
        wg_net = self.s.wg_subnet
        lans = [n.strip() for n in self.s.lan_subnets.split(",") if n.strip()]
        for peer in self.db.wireguard_peers():
            src = f"{peer['ip']}/32"
            await self._run("iptables", "-A", CHAIN, "-s", src, "-d", wg_net, "-j", "DROP")  # no peer-to-peer
            if peer["tunnel"] == "lan":
                for lan in lans:
                    await self._run("iptables", "-A", CHAIN, "-s", src, "-d", lan, "-j", "ACCEPT")
            if peer["tunnel"] == "full":
                await self._run("iptables", "-A", CHAIN, "-s", src, "-j", "ACCEPT")
            await self._run("iptables", "-A", CHAIN, "-s", src, "-j", "DROP")
        await self._run("iptables", "-A", CHAIN, "-j", "DROP")

    # -- peers ----------------------------------------------------------
    def _next_ip(self) -> str:
        net = ipaddress.ip_network(self.s.wg_subnet, strict=False)
        used = {d["ip"] for d in self.db.list_devices()} | {self.s.wg_server_ip}
        for host in net.hosts():
            if str(host) not in used:
                return str(host)
        raise RuntimeError("No free tunnel addresses left")

    def client_config(self, client_private: str, psk: str, ip: str, tunnel: str) -> str:
        if tunnel == "full":
            allowed = "0.0.0.0/0, ::/0"
        elif tunnel == "lan":
            allowed = ", ".join([f"{self.s.wg_server_ip}/32"] +
                                [n.strip() for n in self.s.lan_subnets.split(",") if n.strip()])
        else:
            allowed = f"{self.s.wg_server_ip}/32"
        endpoint = self.s.public_host or "SET-PUBLIC_HOST-IN-.env"
        return (
            "[Interface]\n"
            f"PrivateKey = {client_private}\n"
            f"Address = {ip}/32\n"
            f"DNS = {self.s.wg_server_ip}\n"
            f"MTU = {self.s.wg_mtu}\n\n"
            "[Peer]\n"
            f"PublicKey = {self.server_public}\n"
            f"PresharedKey = {psk}\n"
            f"Endpoint = {endpoint}:{self.s.wg_port}\n"
            f"AllowedIPs = {allowed}\n"
            "PersistentKeepalive = 25\n"
        )

    async def create_peer(self, name: str, tunnel: str, mode: str) -> dict:
        if tunnel not in TUNNEL_MODES:
            raise ValueError(f"tunnel must be one of {TUNNEL_MODES}")
        client_private, client_public = generate_keypair()
        psk = generate_psk()
        ip = self._next_ip()
        device_id = self.db.add_device(name, ip, "wireguard", mode, tunnel, client_public, psk)
        if self.active:
            await self._add_peer_to_interface(client_public, psk, ip)
            await self.apply_firewall()
        config = self.client_config(client_private, psk, ip, tunnel)
        # The client's private key is returned once and never stored on the server.
        return {"device_id": device_id, "ip": ip, "config": config, "qr_svg": qr_svg(config)}

    async def remove_peer(self, device: dict) -> None:
        if self.active and device.get("wg_public_key"):
            await self._run("wg", "set", self.s.wg_interface, "peer", device["wg_public_key"], "remove",
                            check=False)
        self.db.delete_device(device["id"])
        if self.active:
            await self.apply_firewall()

    async def peer_status(self) -> dict[str, int]:
        """public key -> seconds since last handshake (0 = never)"""
        if not self.active:
            return {}
        code, out = await self._run("wg", "show", self.s.wg_interface, "latest-handshakes", check=False)
        if code != 0:
            return {}
        result = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                ts = int(parts[1])
                result[parts[0]] = int(time.time()) - ts if ts else 0
        return result
