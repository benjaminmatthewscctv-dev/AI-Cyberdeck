#!/usr/bin/env python3
"""gps_logger.py HOURS - log every GNSS sentence from the Wio Tracker L1 (deck-tracker firmware) with a Pi timestamp, and keep
a rolling precision summary. On every (re)connect: all constellations (GPS+BeiDou+GLONASS), every L76K output sentence incl.
GSA (DOPs, satellites used), GSV (signal strength per satellite) and GST (error estimates, if the receiver sends it).
  ~/tracker/gps_log/<start>.jsonl   every line: {...tracker json..., "pi_t": unix time}
  ~/tracker/gps_log/summary.json    rewritten every 5 s: fix, position, sats used / in view per system, DOPs, SNR, GST sigma"""
import glob, json, os, sys, time
import serial  # python3-serial

HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 3
D = os.path.expanduser("~/tracker/gps_log"); os.makedirs(D, exist_ok=True)
LOG = os.path.join(D, time.strftime("%Y%m%d_%H%M%S") + ".jsonl"); SUM = os.path.join(D, "summary.json")
# PCAS04,7 = GPS + BeiDou + GLONASS. PCAS03 = output rate (in fixes) of GGA,GLL,GSA,GSV,RMC,VTG,ZDA,ANT,DHV,LPS,-,-,UTC,GST
INIT = ["gps on", "gps raw on", "gps cmd PCAS04,7", "gps cmd PCAS03,1,1,1,1,1,1,1,1,0,0,,,1,1", "gps period 1000"]
TALK = {"GP": "GPS", "BD": "BeiDou", "GB": "BeiDou", "GL": "GLONASS", "GA": "Galileo", "GQ": "QZSS", "GN": "multi"}
st = {"started": time.strftime("%Y-%m-%dT%H:%M:%S"), "log": LOG, "usb_drops": 0, "gsv": {}, "used": {}, "dop": {}, "gst": {}, "best": {}}
end = time.time() + HOURS * 3600; last_sum = 0.0


def nmea(s):
    if not s.startswith("$") or "*" not in s: return
    f = s[1:s.index("*")].split(","); tag = f[0]; talker, typ = tag[:2], tag[2:]
    sysname = TALK.get(talker, talker)
    try:
        if typ == "GSV":                       # satellites in view: PRN, elevation, azimuth, SNR (dB-Hz)
            sats = st["gsv"].setdefault(sysname, {})
            if f[2] == "1": sats.clear()
            for i in range(4, len(f) - 3, 4):
                if f[i]: sats[f[i]] = int(f[i + 3]) if f[i + 3] else 0
        elif typ == "GSA":                     # satellites used in the fix + PDOP / HDOP / VDOP (NMEA 4.1 adds a system id)
            sysid = {"1": "GPS", "2": "GLONASS", "3": "Galileo", "4": "BeiDou"}.get(f[18], sysname) if len(f) > 18 else sysname
            st["used"][sysid] = [p for p in f[3:15] if p]
            st["dop"] = {"mode": {"1": "no fix", "2": "2D", "3": "3D"}.get(f[2], f[2]), "pdop": f[15], "hdop": f[16], "vdop": f[17]}
        elif typ == "GST":                     # pseudorange error statistics: 1-sigma lat / lon / alt error in metres
            st["gst"] = {"rms": f[2], "sigma_lat_m": f[6], "sigma_lon_m": f[7], "sigma_alt_m": f[8] if len(f) > 8 else ""}
    except (IndexError, ValueError):
        pass


def write_summary():
    snr = [v for s in st["gsv"].values() for v in s.values() if v]
    st["in_view"] = {k: len(v) for k, v in st["gsv"].items()}
    st["in_view_with_signal"] = len(snr)
    st["snr_max"] = max(snr) if snr else 0
    st["snr_avg_top4"] = round(sum(sorted(snr)[-4:]) / min(4, len(snr)), 1) if snr else 0
    st["used_count"] = sum(len(v) for v in st["used"].values())
    st["updated"] = time.strftime("%H:%M:%S")
    tmp = SUM + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, SUM)


with open(LOG, "a") as out:
    while time.time() < end:
        p = next((os.path.realpath(d) for d in glob.glob("/dev/serial/by-id/*") if "TRACKER" in d.upper()), None)
        if not p: time.sleep(1); continue
        try:
            s = serial.Serial(p, 115200, timeout=0.5)
            for c in INIT: s.write((c + "\n").encode()); time.sleep(0.15)
            while time.time() < end:
                l = s.readline().decode(errors="replace").strip()
                if l.startswith("{") and l.endswith("}"):
                    out.write(l[:-1] + ",\"pi_t\":%.2f}\n" % time.time()); out.flush()
                    try: j = json.loads(l)
                    except ValueError: j = {}
                    if j.get("t") == "nmea": nmea(j.get("s", ""))
                    elif j.get("t") == "gps":
                        st["fix"] = j
                        if j.get("fix") and (not st["best"] or float(j.get("hdop", 99)) < float(st["best"].get("hdop", 99))): st["best"] = j
                    elif j.get("t") == "sys": st["sys"] = j
                if time.time() - last_sum > 5: last_sum = time.time(); write_summary()
        except (serial.SerialException, OSError):
            st["usb_drops"] += 1; time.sleep(1)
write_summary()
