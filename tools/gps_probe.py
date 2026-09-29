#!/usr/bin/env python3
"""gps_probe - identify the GPS module on the UNO Q (and its compass) from what the chip says about itself.

Runs on the UNO Q next to deckworker, through the same arduino-router socket; needs mcu_sensors 0.8+, whose loop asks the u-blox
receiver once per boot (15 s after it starts talking) and keeps the raw answers for gps_probe(). Decoded here:
  MON-VER     software / hardware version and the extension strings (FWVER, PROTVER, MOD = module name, supported GNSS, ...)
  SEC-UNIQID  the chip's unique ID
  MON-GNSS    which constellations the hardware supports, has on by default, and has on now
  MON-HW      antenna supervisor state and power, noise level, AGC, jamming indicator
  CFG-NAV5    dynamic platform model (portable / automotive / ...), fix mode, minimum elevation
  CFG-RATE    navigation rate      CFG-PRT (UART1) baud and protocols      CFG-GNSS  the constellation blocks
  compass     ID/config registers: QMC5883L at 0x0D (reg 0x0D reads 0xFF), HMC5883L at 0x1E (regs 0x0A-0x0C = "H43"), IST8310

  ~/deckd-venv/bin/python gps_probe.py [--json] [--raw]
"""
import json, os, struct, sys, time
sys.path.insert(0, os.path.expanduser("~/deckworker"))
from bridge import Router

SOCKET = os.environ.get("DECK_ROUTER_SOCKET", "/var/run/arduino-router.sock")
GNSS_BITS = ["GPS", "GLONASS", "BeiDou", "Galileo"]
GNSS_IDS = {0: "GPS", 1: "SBAS", 2: "Galileo", 3: "BeiDou", 4: "IMES", 5: "QZSS", 6: "GLONASS"}
DYN = {0: "portable", 2: "stationary", 3: "pedestrian", 4: "automotive", 5: "sea", 6: "airborne <1g", 7: "airborne <2g",
       8: "airborne <4g", 9: "wrist", 10: "bike"}


def fetch(r, wait=60):
    """the whole probe text from the sketch (it hands it out in pieces)"""
    t0 = time.time()
    while True:
        a = str(r.call("gps_probe", timeout=3.0))
        if a != "pending": break
        if time.time() - t0 > wait: raise SystemExit("the sketch has not probed the module yet (is the GPS talking?)")
        time.sleep(2)
    parts = {}
    for _ in range(40):
        if a == "END":
            if parts: break
        else:
            head, _, text = a.partition(":"); k, n = head.split("/"); parts[int(k)] = text
            if len(parts) == int(n): break
        a = str(r.call("gps_probe", timeout=3.0))
    return "".join(parts[k] for k in sorted(parts))


def cstr(b): return b.split(b"\0")[0].decode("ascii", "replace").strip()


def bits(mask, names): return "+".join(n for k, n in enumerate(names) if mask >> k & 1 and n) or "none"


def decode(text):
    raw = {}
    for item in filter(None, text.split(";")):
        k, _, v = item.partition(":"); raw[k] = None if v == "-" else bytes.fromhex(v)
    out = {}
    p = raw.get("0A04")
    if p: out["mon_ver"] = {"sw": cstr(p[0:30]), "hw": cstr(p[30:40]), "ext": [cstr(p[40 + 30 * k:70 + 30 * k]) for k in range((len(p) - 40) // 30)]}
    p = raw.get("2703")
    if p and len(p) >= 9: out["unique_id"] = p[4:9].hex()
    p = raw.get("0A28")
    if p and len(p) >= 8:
        out["gnss_support"] = {"supported": bits(p[1], GNSS_BITS), "default": bits(p[2], GNSS_BITS), "enabled": bits(p[3], GNSS_BITS),
                               "max_concurrent": p[4]}
    p = raw.get("0A09")
    if p and len(p) >= 60:
        noise, agc = struct.unpack_from("<HH", p, 16)
        out["hw"] = {"antenna": {0: "init", 1: "unknown", 2: "OK", 3: "SHORT", 4: "OPEN"}.get(p[20], p[20]),
                     "antenna_power": {0: "off", 1: "on", 2: "unknown"}.get(p[21], p[21]), "noise_per_ms": noise, "agc": agc,
                     "agc_pct": round(agc / 8191 * 100, 1), "jamming": {0: "unknown", 1: "ok", 2: "warning", 3: "critical"}.get(p[22] >> 2 & 3),
                     "jam_ind": p[45], "rtc_calibrated": bool(p[22] & 1)}
    p = raw.get("0624")
    if p and len(p) >= 36:
        out["nav5"] = {"dyn_model": DYN.get(p[2], p[2]), "fix_mode": {1: "2D only", 2: "3D only", 3: "auto 2D/3D"}.get(p[3], p[3]),
                       "min_elev_deg": struct.unpack_from("<b", p, 12)[0], "pdop_mask": p[14] / 10 + p[15] * 25.6,
                       "pacc_mask_m": struct.unpack_from("<H", p, 18)[0], "cno_thresh_sats": p[24], "cno_thresh_dbhz": p[25]}
    p = raw.get("0608")
    if p and len(p) >= 6:
        ms, nav, ref = struct.unpack_from("<HHH", p, 0); out["rate"] = {"meas_ms": ms, "nav_per_meas": nav, "time_ref": ref}
    p = raw.get("0600")
    if p and len(p) >= 20:
        baud = struct.unpack_from("<I", p, 8)[0]; inp, outp = struct.unpack_from("<HH", p, 12)
        out["uart1"] = {"baud": baud, "in": bits(inp, ["UBX", "NMEA", "RTCM2", "", "", "RTCM3"]), "out": bits(outp, ["UBX", "NMEA", "", "", "", "RTCM3"])}
    p = raw.get("063E")
    if p and len(p) >= 4:
        out["cfg_gnss"] = {"trk_ch_hw": p[1], "trk_ch_use": p[2],
                           "blocks": ["%s %d/%d %s" % (GNSS_IDS.get(p[4 + 8 * k], p[4 + 8 * k]), p[5 + 8 * k], p[6 + 8 * k], "on" if p[8 + 8 * k] & 1 else "off")
                                      for k in range(p[3]) if 4 + 8 * k + 7 < len(p)]}
    comp = {k: v.hex() for k, v in raw.items() if k.startswith("W") and v is not None}
    guess = []
    if raw.get("W0D0D") == b"\xff": guess.append("QMC5883L at 0x0D (chip ID 0xFF)")
    elif "W0D0D" in comp: guess.append("something at 0x0D, ID 0x%s (not a QMC5883L's 0xFF)" % comp["W0D0D"])
    if raw.get("W1E0A") == b"H43": guess.append("HMC5883L at 0x1E")
    if raw.get("W0E00") == b"\x10" or raw.get("W0C00") == b"\x10": guess.append("IST8310")
    out["compass"] = {"registers": comp, "chip": guess or ["no known compass ID"]}
    out["missing"] = [k for k, v in raw.items() if v is None and not k.startswith("W")]
    return out, raw


def main():
    r = Router(SOCKET); text = fetch(r); r.close()
    out, raw = decode(text)
    if "--raw" in sys.argv: print(text)
    if "--json" in sys.argv: print(json.dumps(out, indent=1)); return
    for k, v in out.items(): print("%-13s %s" % (k, json.dumps(v)))


if __name__ == "__main__":
    main()
