"""The room-sensing page for the gauge: presence and vitals from the ESP32-C5 node, drawn at the gauge's 800x480.

Reads the CSI dashboard's /api/status (Dev-tech csi-dash on deckhub) and draws: occupied / empty and why, breathing and heart rate
with how sure the estimate is, the live breathing waveform, and the link. Estimates are shown honestly: a solid number only when its
confidence is reasonable, dimmed and marked "uncertain" when weak, "--" when there is nothing usable, and "moving" when motion makes
vitals meaningless. This is WiFi sensing, not a medical device - the page says so.
"""
import json, os, time, urllib.request

from PIL import Image, ImageDraw, ImageFont

W, H = 800, 480
BG, PANEL, LINE = (10, 14, 20), (21, 28, 38), (42, 52, 66)
TEXT, DIM, FAINT = (232, 238, 244), (122, 138, 154), (70, 82, 96)
TEAL, CORAL, GREEN, AMBER = (60, 200, 190), (240, 120, 90), (70, 210, 110), (240, 180, 50)
SOLID, WEAK = 0.30, 0.15                        # confidence: at or above SOLID shown plainly, WEAK..SOLID dimmed, below WEAK "--"

_fonts = {}


def font(size, bold=False):
    key = (size, bold)
    if key not in _fonts:
        names = (["DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arialbd.ttf"] if bold else
                 ["DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf"])
        for n in names:
            try: _fonts[key] = ImageFont.truetype(n, size); break
            except OSError: continue
        else: _fonts[key] = ImageFont.load_default()
    return _fonts[key]


STALE_S = 6.0                                   # the frame count has not moved for this long: the node has stopped sending
_seen = {"frames": None, "changed": 0.0}


def fetch(url, timeout=1.5):
    """-> the dashboard's status dict (with "stale": True when no new CSI has arrived for STALE_S), or None.
    The dashboard keeps reporting its last window, packet rate included, after the node stops - only the frame count shows it."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r: status = json.load(r)
    except Exception:
        return None
    frames = (status.get("stats") or {}).get("n_frames_total")
    if frames != _seen["frames"]: _seen["frames"] = frames; _seen["changed"] = time.time()
    status["stale"] = time.time() - _seen["changed"] > STALE_S
    return status


def is_live(status):
    return (bool(status) and status.get("status") == "ok" and not status.get("stale")
            and (status.get("stats") or {}).get("packet_rate", 0) > 1)


def _card(d, box, title, color):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, radius=14, fill=PANEL)
    d.rectangle((x0, y0 + 14, x0 + 5, y1 - 14), fill=color)
    d.text((x0 + 22, y0 + 14), title, font=font(17, True), fill=DIM)


def _conf_bar(d, x, y, w, conf, color):
    d.rounded_rectangle((x, y, x + w, y + 8), radius=4, fill=LINE)
    if conf > 0: d.rounded_rectangle((x, y, x + max(8, int(w * min(conf, 1.0))), y + 8), radius=4, fill=color)


def _vital(d, box, title, unit, est, color, moving):
    _card(d, box, title, color)
    x0, y0, x1, y1 = box
    rate, conf = (est or {}).get("rate_bpm"), float((est or {}).get("confidence") or 0)
    if moving:
        value, note, vcolor = "--", "paused while moving", FAINT
    elif rate is None or conf < WEAK:
        value, note, vcolor = "--", "no clear signal", FAINT
    elif conf < SOLID:
        value, note, vcolor = "%.0f" % rate, "uncertain", tuple(int(c * 0.6) for c in color)
    else:
        value, note, vcolor = "%.0f" % rate, "", color
    d.text((x1 - 22, y0 + 16), "confidence %d%%" % round(conf * 100), font=font(14), fill=FAINT, anchor="ra")
    big = font(58, True)
    d.text((x0 + 22, y0 + 38), value, font=big, fill=vcolor)
    vx = x0 + 22 + d.textlength(value, font=big) + 14
    d.text((vx, y0 + 50), unit, font=font(18), fill=DIM)
    if note: d.text((vx, y0 + 74), note, font=font(16), fill=AMBER if note == "uncertain" else FAINT)
    _conf_bar(d, x0 + 22, y1 - 20, x1 - x0 - 44, conf, color)


def render(status, now=None):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    now = now or time.localtime()
    live = is_live(status)
    st = (status or {}).get("stats") or {}
    pres = (status or {}).get("presence") or {}
    vit = (status or {}).get("vitals") or {}

    # top bar
    d.text((24, 14), "ROOM SENSING", font=font(22, True), fill=TEAL)
    d.text((W - 24, 14), time.strftime("%H:%M", now), font=font(22, True), fill=TEXT, anchor="ra")
    d.line((24, 50, W - 24, 50), fill=LINE, width=1)

    if not live:
        msg = "No data from the C5 node" if status else "CSI dashboard not reachable"
        d.text((W // 2, 200), msg, font=font(34, True), fill=DIM, anchor="mm")
        d.text((W // 2, 250), "the node sends CSI to deckhub over WiFi (UDP 5566)", font=font(18), fill=FAINT, anchor="mm")
        return img

    # presence
    occupied = bool(pres.get("occupied")); reason = pres.get("reason") or ""
    moving = occupied and reason == "motion"
    color = GREEN if occupied else FAINT
    _card(d, (24, 66, 296, 330), "PRESENCE", color)
    d.ellipse((52, 114, 92, 154), fill=color)
    if occupied: d.ellipse((44, 106, 100, 162), outline=color, width=3)
    d.text((114, 116), "OCCUPIED" if occupied else "EMPTY", font=font(28, True), fill=TEXT if occupied else DIM)
    d.text((46, 178), {"motion": "someone moving", "breathing": "someone still, breathing"}.get(reason, reason or "no one detected"),
           font=font(17), fill=DIM)
    ratio = float(pres.get("ratio") or 0)
    d.text((46, 232), "activity", font=font(14), fill=FAINT)
    _conf_bar(d, 46, 254, 228, min(ratio / 6.0, 1.0), color)
    d.text((46, 274), "%.1fx the empty-room baseline" % ratio, font=font(14), fill=FAINT)

    # vitals
    _vital(d, (312, 66, 776, 194), "BREATHING", "breaths/min", vit.get("respiration"), TEAL, moving)
    _vital(d, (312, 202, 776, 330), "HEART", "beats/min", vit.get("heart"), CORAL, moving)

    # breathing waveform
    d.rounded_rectangle((24, 342, 776, 432), radius=14, fill=PANEL)
    vals = ((status or {}).get("waveform") or {}).get("values") or []
    if len(vals) > 2:
        vals = vals[-360:]
        lo, hi = min(vals), max(vals); span = (hi - lo) or 1.0
        pts = [(40 + i * (720 / (len(vals) - 1)), 424 - (v - lo) / span * 50) for i, v in enumerate(vals)]
        d.line(pts, fill=TEAL if not moving else FAINT, width=2, joint="curve")
    d.text((40, 348), "breathing waveform, last %d s" % int(len(vals) / float(((status or {}).get("waveform") or {}).get("fs") or 20)),
           font=font(13), fill=FAINT)

    # footer
    d.text((24, 446), "ESP32-C5  ch %s  %.0f pkt/s  %.0f dBm" % (st.get("channel", "?"), st.get("packet_rate", 0), st.get("rssi", 0)),
           font=font(14), fill=DIM)
    d.text((W - 24, 446), "WiFi sensing estimate - not a medical device", font=font(14), fill=FAINT, anchor="ra")
    return img


if __name__ == "__main__":                       # preview: python sensing_panel.py [status.json] [out.png]
    import sys
    s = json.load(open(sys.argv[1])) if len(sys.argv) > 1 and os.path.exists(sys.argv[1]) else None
    render(s).save(sys.argv[2] if len(sys.argv) > 2 else "sensing_preview.png")
