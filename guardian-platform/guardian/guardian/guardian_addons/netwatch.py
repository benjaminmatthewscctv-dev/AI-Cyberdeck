"""Network watch: which devices are on the home network, and a warning when a new one appears.

The node reads its own neighbour table (`ip neigh` on the Pi, `arp -a` on Windows) every few minutes. That
table holds every device the node has exchanged traffic with recently, which is every device in the house
once the router hands out this node as the DNS server. No packets are sent and nothing is scanned.

The first reading is the baseline: those devices are listed without an alert. A hardware address seen for
the first time after that is "new" until a person names or trusts it in /admin -> Network, and raises one
notification. Phones often use a private (randomised) address per Wi-Fi network; it is stable for this
network, and is marked so a "new" phone after a reset is not a surprise.

Node-local on purpose: hardware addresses never replicate to the other node and never leave the house.

    GET    /api/admin/network                  devices, last reading
    POST   /api/admin/network/scan             read the table now
    POST   /api/admin/network/{mac}            {name?, trusted?}
    DELETE /api/admin/network/{mac}            forget a device that is gone
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import sqlite3
import subprocess
import time
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

log = logging.getLogger("guardian.netwatch")
SCAN_EVERY_S = 300
_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
_WIN = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\w+)", re.M)
_LINUX = re.compile(r"^(\S+)\s+dev\s+\S+\s+lladdr\s+([0-9a-fA-F:]{17})\s+(\w+)", re.M)

SCHEMA = """
CREATE TABLE IF NOT EXISTS net_devices (
    mac TEXT PRIMARY KEY, ip TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
    first_seen REAL NOT NULL, last_seen REAL NOT NULL
);
"""


class LabelBody(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    trusted: Optional[bool] = None


def parse_neighbours(text: str) -> list[tuple[str, str]]:
    """(ip, mac) pairs from `arp -a` (Windows) or `ip neigh` (Linux) output."""
    out = []
    for ip, mac, kind in _WIN.findall(text):
        if kind.lower() == "dynamic":
            out.append((ip, mac.lower().replace("-", ":")))
    for ip, mac, state in _LINUX.findall(text):
        if state.upper() not in ("FAILED", "INCOMPLETE"):
            out.append((ip, mac.lower()))
    return out


def read_neighbours() -> str:
    cmd = ["arp", "-a"] if os.name == "nt" else ["ip", "neigh", "show"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=flags).stdout


def is_private(mac: str) -> bool:
    """A locally administered address: the randomised kind phones use per network."""
    return bool(int(mac[:2], 16) & 0x02)


class NetWatch:
    def __init__(self, conn: sqlite3.Connection, lan_subnets: str, reader: Callable[[], str] = read_neighbours,
                 notify: Optional[Callable[[str, str], Any]] = None):
        self.conn, self.reader, self.notify = conn, reader, notify or (lambda t, m: None)
        self.nets = []
        for part in (lan_subnets or "").split(","):
            try:
                self.nets.append(ipaddress.ip_network(part.strip(), strict=False))
            except ValueError:
                pass
        self.last_scan = 0.0
        self.error = ""
        conn.executescript(SCHEMA)
        conn.commit()

    def _mine(self, ip: str, mac: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if int(mac[:2], 16) & 0x01 or mac == "ff:ff:ff:ff:ff:ff":      # multicast / broadcast entries
            return False
        return any(addr in n for n in self.nets)

    def scan(self) -> dict:
        try:
            pairs = [(ip, mac) for ip, mac in parse_neighbours(self.reader()) if self._mine(ip, mac)]
            self.error = ""
        except Exception as exc:                                       # no arp / ip tool, timeout
            self.error = (str(exc).splitlines() or ["could not read the neighbour table"])[0][:120]
            return {"ok": False, "error": self.error}
        now = time.time()
        baseline = self.conn.execute("SELECT COUNT(*) FROM net_devices").fetchone()[0] == 0
        new = []
        for mac, ip in {m: i for i, m in pairs}.items():              # one row per hardware address
            row = self.conn.execute("SELECT state FROM net_devices WHERE mac=?", (mac,)).fetchone()
            if row:
                self.conn.execute("UPDATE net_devices SET ip=?, last_seen=? WHERE mac=?", (ip, now, mac))
            else:
                self.conn.execute("INSERT INTO net_devices(mac, ip, state, first_seen, last_seen) VALUES (?,?,?,?,?)",
                                  (mac, ip, "baseline" if baseline else "new", now, now))
                if not baseline:
                    new.append(ip)
        self.conn.commit()
        self.last_scan = now
        for ip in new[:3]:                                             # a burst (guests arriving) is one or two alerts, not twenty
            self.notify("New device on your network", f"A device not seen before joined at {ip}. "
                        "If you do not recognise it, look at Network in Security Center.")
        return {"ok": True, "seen": len(pairs), "new": len(new)}

    def devices(self) -> list[dict]:
        rows = self.conn.execute("SELECT mac, ip, name, state, first_seen, last_seen FROM net_devices ORDER BY state='new' DESC, last_seen DESC").fetchall()
        return [{"mac": r[0], "ip": r[1], "name": r[2], "state": r[3], "first_seen": r[4], "last_seen": r[5], "private": is_private(r[0])}
                for r in rows]

    def summary(self) -> dict:
        week = time.time() - 7 * 86400
        total, new = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(state='new'), 0) FROM net_devices WHERE last_seen>?", (week,)).fetchone()
        return {"devices": total, "new": new}

    def label(self, mac: str, name: str | None, trusted: bool | None) -> bool:
        if not self.conn.execute("SELECT 1 FROM net_devices WHERE mac=?", (mac,)).fetchone():
            return False
        if name is not None:
            self.conn.execute("UPDATE net_devices SET name=? WHERE mac=?", (name.strip()[:60], mac))
        if trusted is not None:
            self.conn.execute("UPDATE net_devices SET state=? WHERE mac=?", ("trusted" if trusted else "new", mac))
        elif name:                                                     # naming a device says you know it
            self.conn.execute("UPDATE net_devices SET state='trusted' WHERE mac=? AND state='new'", (mac,))
        self.conn.commit()
        return True

    def forget(self, mac: str) -> bool:
        cur = self.conn.execute("DELETE FROM net_devices WHERE mac=?", (mac,))
        self.conn.commit()
        return cur.rowcount == 1


def mount_netwatch(app: FastAPI, *, conn: sqlite3.Connection, settings, require_auth: Callable,
                   notify: Optional[Callable[[str, str], Any]] = None) -> NetWatch:
    nw = NetWatch(conn, getattr(settings, "lan_subnets", ""), notify=notify)
    app.state.netwatch = nw
    r = APIRouter(prefix="/api/admin/network", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    def _mac(mac: str) -> str:
        mac = mac.lower()
        if not _MAC.match(mac):
            raise HTTPException(400, "Not a hardware address")
        return mac

    @r.get("")
    def view():
        return {"devices": nw.devices(), "last_scan": nw.last_scan, "error": nw.error, "summary": nw.summary()}

    @r.post("/scan")
    async def scan():
        return await asyncio.to_thread(nw.scan)

    @r.post("/{mac}")
    def label(mac: str, body: LabelBody):
        if not nw.label(_mac(mac), body.name, body.trusted):
            raise HTTPException(404, "No such device")
        return {"ok": True}

    @r.delete("/{mac}")
    def forget(mac: str):
        if not nw.forget(_mac(mac)):
            raise HTTPException(404, "No such device")
        return {"ok": True}

    app.include_router(r)

    if not getattr(settings, "offline", False):
        @app.on_event("startup")
        async def _loop():
            async def run():
                while True:
                    try:
                        await asyncio.to_thread(nw.scan)
                    except Exception:
                        log.exception("network reading failed")
                    await asyncio.sleep(SCAN_EVERY_S)
            asyncio.create_task(run())
    return nw
