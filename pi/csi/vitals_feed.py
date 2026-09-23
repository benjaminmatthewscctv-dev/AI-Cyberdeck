#!/usr/bin/env python3
"""vitals-feed - sends presence, vitals and the breathing waveform back to the mobile node for its own display.

The CSI dashboard (csi-dash) works them out on deckhub from the C5's CSI, and only listens on the Tailscale address. Rather than
opening it to the shared WiFi, this sends one short text line to the C5 (deck-c5.local, UDP 5567) twice a second; the C5 hands it
to the display board on its GPIO23/24 link unchanged:

  VIT1,<live 0/1>,<occupied 0/1>,<reason>,<activity ratio>,<breaths/min>,<conf 0-100>,<beats/min>,<conf 0-100>,<pkt/s>,<window s>;<w0>,<w1>,...

  - rates are "-" when there is no estimate; confidences are percent
  - live is 0 when the node has stopped sending (the dashboard keeps its last window, so the frame count is checked)
  - the waveform is the last <window s> of the breathing signal as 120 values 0..99 (empty when there is none)

  journalctl -u vitals-feed -f
"""
import json, os, socket, time, urllib.request

STATUS_URL = os.environ.get("VITALS_URL", "http://100.100.233.56:8000/api/status")
NODE = os.environ.get("VITALS_NODE", "deck-c5.local")
PORT = int(os.environ.get("VITALS_PORT", "5567"))
PERIOD_S, STALE_S, POINTS = 0.5, 6.0, 120


def fetch():
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=1.5) as r: return json.load(r)
    except Exception:
        return None


def rate(est):
    r = (est or {}).get("rate_bpm")
    return ("%.0f" % r if r is not None else "-"), "%d" % round(100 * float((est or {}).get("confidence") or 0))


def waveform(status):
    w = (status or {}).get("waveform") or {}
    vals, fs = w.get("values") or [], float(w.get("fs") or 20)
    if len(vals) < 3: return [], 0
    vals = vals[-int(fs * 20):]                                        # the last 20 s at most
    lo, hi = min(vals), max(vals); span = (hi - lo) or 1.0
    step = len(vals) / float(POINTS)
    pts = [vals[min(len(vals) - 1, int(i * step))] for i in range(POINTS)] if len(vals) > POINTS else vals
    return [int((v - lo) / span * 99) for v in pts], round(len(vals) / fs)


def line(status, live):
    if not status: return "VIT1,0,0,,0,-,0,-,0,0,0;"
    st, pres, vit = status.get("stats") or {}, status.get("presence") or {}, status.get("vitals") or {}
    rr, rrc = rate(vit.get("respiration")); hr, hrc = rate(vit.get("heart"))
    wave, secs = waveform(status)
    return "VIT1,%d,%d,%s,%.1f,%s,%s,%s,%s,%.0f,%d;%s" % (
        live, bool(pres.get("occupied")), (pres.get("reason") or "").replace(",", " ")[:16], float(pres.get("ratio") or 0),
        rr, rrc, hr, hrc, float(st.get("packet_rate") or 0), secs, ",".join(map(str, wave)))


def main():
    print("vitals-feed: %s -> %s:%d every %.1f s" % (STATUS_URL, NODE, PORT, PERIOD_S), flush=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    addr, resolved_at, frames, changed, said = None, 0.0, None, 0.0, None
    while True:
        t0 = time.time()
        if not addr or t0 - resolved_at > 60:
            try: addr = socket.getaddrinfo(NODE, None, socket.AF_INET)[0][4][0]; resolved_at = t0
            except OSError: addr = None
            if addr != said: print("node: %s" % (addr or "not found"), flush=True); said = addr
        status = fetch()
        n = ((status or {}).get("stats") or {}).get("n_frames_total")
        if n != frames: frames, changed = n, t0
        live = int(bool(status) and status.get("status") == "ok" and t0 - changed <= STALE_S)
        if addr:
            try: sock.sendto(line(status, live).encode(), (addr, PORT))
            except OSError: addr = None
        time.sleep(max(0.05, PERIOD_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
