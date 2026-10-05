"""Radio signatures of Flock Safety hardware (cameras, their battery packs, Raven gunshot detectors), heard passively.

Signatures are from the flock-you project (colonelpanichacks/flock-you, MIT): field research plus strings pulled from
Flock firmware. Nothing here connects to or queries a device; only advertisements and beacons that are broadcast
to everyone are read.

Privacy: a "nearby" snapshot logged with a detection keeps no names and no real addresses for devices that do not
match a signature (people's phones, watches, cars). Those are kept as a keyed hash that changes every day, so one
drive's log can say "the same unknown device was near three cameras" without being able to follow anyone.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from pathlib import Path

FLOCK_COMPANY_IDS = {0x09C8: "XUNTONG (Flock battery pack)"}
FLOCK_UUIDS = {
    "e8ccbb38-9532-46a8-9fe5-1814df172e6f": "Flock accessory service",
    "00001530-1212-efde-1523-785feabcd123": "Nordic DFU (Flock firmware updates)",
}
RAVEN_UUID_RANGE = (0x3100, 0x3500)              # 16-bit services on Raven units
_PENGUIN = re.compile(r"^Penguin-\d{10}$")
_TEN_DIGITS = re.compile(r"^\d{10}$")
FLOCK_OUIS = {"b4:1e:52": "Flock Safety (IEEE MA-L)"}
# OUIs from field reports are shared with ordinary gear (Espressif, Quectel...): weak evidence on their own
WEAK_OUIS = {"70:c9:4e", "3c:91:80", "d8:f3:bc", "80:30:49", "b8:35:32", "14:5a:fc", "74:4c:a1", "08:3a:88", "9c:2f:9d",
             "c0:35:32", "94:08:53", "e4:aa:ea", "f4:6a:dd", "e0:0a:f6", "24:b2:b9", "00:f4:8d", "d0:39:57", "e8:d0:fc",
             "e0:4f:43", "b8:1e:a4", "70:08:94", "58:8e:81", "ec:1b:bd", "3c:71:bf", "58:00:e3", "90:35:ea", "5c:93:a2",
             "64:6e:69", "48:27:ea", "a4:cf:12", "14:b5:cd", "82:6b:f2", "00:03:7f"}


def _uuid16(u: str) -> int | None:
    u = u.lower()
    if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
        return int(u[4:8], 16)
    return None


def classify_ble(address: str, name: str | None, company_ids, service_uuids) -> tuple[str, list[str]]:
    """('high' | 'medium' | 'low' | '', reasons) for one BLE advertisement."""
    reasons, score = [], 0
    name = (name or "").strip()
    if _PENGUIN.match(name):
        reasons.append(f"name {name} (Flock Penguin battery)"); score += 3
    elif name == "FS Ext Battery":
        reasons.append("name FS Ext Battery (Flock)"); score += 3
    elif "flock" in name.lower() or "raven" in name.lower():
        reasons.append(f"name {name}"); score += 2
    elif _TEN_DIGITS.match(name):
        reasons.append("10-digit name (Flock serial style)"); score += 1
    elif name == "DfuTarg":
        reasons.append("DfuTarg (firmware update mode)"); score += 1
    for cid in company_ids or ():
        if cid in FLOCK_COMPANY_IDS:
            reasons.append(f"maker 0x{cid:04X} {FLOCK_COMPANY_IDS[cid]}"); score += 2
    for u in service_uuids or ():
        u = u.lower()
        if u in FLOCK_UUIDS:
            reasons.append(FLOCK_UUIDS[u]); score += 3 if "accessory" in FLOCK_UUIDS[u] else 1
        s = _uuid16(u)
        if s is not None and RAVEN_UUID_RANGE[0] <= s <= RAVEN_UUID_RANGE[1]:
            reasons.append(f"Raven service 0x{s:04X}"); score += 2
    if address[:8].lower() in FLOCK_OUIS:
        reasons.append(FLOCK_OUIS[address[:8].lower()]); score += 3
    level = "high" if score >= 3 else "medium" if score == 2 else "low" if score == 1 else ""
    return level, reasons


def classify_wifi(bssid: str, ssid: str | None) -> tuple[str, list[str]]:
    reasons, score = [], 0
    ssid = ssid or ""
    if re.match(r"^Flock-[0-9A-Fa-f]{4,}$", ssid) or ssid.startswith("Flock Camera net"):
        reasons.append(f"SSID {ssid}"); score += 3
    elif ssid == "Flock":
        reasons.append("SSID Flock"); score += 2
    oui = bssid[:8].lower()
    if oui in FLOCK_OUIS:
        reasons.append(FLOCK_OUIS[oui]); score += 3
    elif oui in WEAK_OUIS and score:
        reasons.append(f"OUI {oui} seen on Flock units"); score += 1
    level = "high" if score >= 3 else "medium" if score == 2 else "low" if score == 1 else ""
    return level, reasons


class DailyHasher:
    """Keyed hash of a device address; the key lives in ~/roadwatch and the day is mixed in, so hashes from
    different days cannot be linked and the log alone cannot be reversed to an address."""

    def __init__(self, key_path: Path | None = None):
        key = None
        if key_path:
            try:
                key = bytes.fromhex(Path(key_path).read_text().strip())
            except (OSError, ValueError):
                key = secrets.token_bytes(32)
                Path(key_path).write_text(key.hex())
                Path(key_path).chmod(0o600)
        self.key = key or secrets.token_bytes(32)

    def __call__(self, address: str, day: str | None = None) -> str:
        day = day or time.strftime("%Y-%m-%d")
        return hmac.new(self.key, f"{day}|{address.lower()}".encode(), hashlib.sha256).hexdigest()[:10]


class Heard:
    """What has been heard recently (one minute): matches in full, everything else privacy-reduced."""

    def __init__(self, hasher: DailyHasher, window_s: float = 60.0):
        self.hasher, self.window = hasher, window_s
        self.ble: dict[str, dict] = {}
        self.wifi: dict[str, dict] = {}

    def add_ble(self, address: str, name, rssi, company_ids, service_uuids, now: float | None = None) -> dict:
        now = now or time.time()
        level, reasons = classify_ble(address, name, company_ids, service_uuids)
        rec = {"t": now, "rssi": rssi, "level": level, "reasons": reasons,
               "company_ids": sorted({f"0x{c:04X}" for c in company_ids or ()}), "services": sorted({u.lower() for u in service_uuids or ()})[:6]}
        if level:
            rec.update(address=address, name=name or "")
        self.ble[address] = rec
        return rec

    def add_wifi(self, bssid: str, ssid, signal, now: float | None = None) -> dict:
        now = now or time.time()
        level, reasons = classify_wifi(bssid, ssid)
        rec = {"t": now, "signal": signal, "level": level, "reasons": reasons}
        if level:
            rec.update(bssid=bssid, ssid=ssid or "")
        self.wifi[bssid] = rec
        return rec

    def prune(self, now: float | None = None) -> None:
        now = now or time.time()
        for d in (self.ble, self.wifi):
            for k in [k for k, v in d.items() if now - v["t"] > self.window]:
                del d[k]

    def snapshot(self, now: float | None = None) -> dict:
        """Logged with every detection: what else was on the air there."""
        self.prune(now)
        ble = []
        for addr, r in sorted(self.ble.items(), key=lambda kv: -(kv[1]["rssi"] or -999)):
            item = {"rssi": r["rssi"], "company_ids": r["company_ids"], "services": r["services"]}
            if r["level"]:
                item.update(address=r["address"], name=r["name"], level=r["level"], reasons=r["reasons"])
            else:
                item["id"] = self.hasher(addr)
            ble.append(item)
        wifi = [dict(bssid=r["bssid"], ssid=r["ssid"], signal=r["signal"], level=r["level"], reasons=r["reasons"])
                for r in self.wifi.values() if r["level"]]
        return {"ble_count": len(self.ble), "ble": ble[:40], "wifi_count": len(self.wifi), "wifi_matches": wifi}
