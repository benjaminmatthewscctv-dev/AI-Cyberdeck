"""The deck dashboard for the gauge (800x480): deckhub's system load, the GPS on the UNO Q, the WiFi sensing, and small live windows
from both cameras - everything the deck knows on one page.

  SYSTEM   CPU (all cores, from /proc/stat), GPU (the Pi 5's V3D: busiest queue's share of time, from gpu_stats), memory, CPU
           temperature, SSD use, load
  GPS      from the UNO Q's worker (pansie :8090/sensors, over Tailscale): fix, satellites used/heard, strongest signal, position (only with a
           fix), altitude, speed, compass heading
  CSI      from csi-dash (/api/status): packet rate, RSSI, channel, presence, breathing and heart rate with confidence (same honesty
           rules as the sensing page), the breathing waveform
  SPECTRUM (2026-09-29, in place of the SkyViper window) the WiFi channel as the CSI node sees it: the newest amplitude of every
           subcarrier as bars with a slowly falling peak line, and a waterfall of the last ~60 spectra underneath (newest on top).
           People and motion show up as ripples across the subcarriers; an empty room is a steady picture.
  CAMERAS  deckhub's own ultrawide camera (/dev/shm/pi-camera; the SkyViper is no longer shown here), with the newest
           room label (people from both cameras via the home PC's detector, moving or still), the watch's heart rate and the
           camera's own breathing/heart estimates (camera_vitals.py; dimmed below 50 % confidence)
A Collector thread gathers the slow parts (network) once a second; render() only draws.
"""
import collections, glob, io, json, os, socket, threading, time, urllib.request
from PIL import Image, ImageDraw, ImageStat

import sensing_panel
from sensing_panel import font, BG, PANEL, LINE, TEXT, DIM, FAINT, TEAL, CORAL, GREEN, AMBER, SOLID, WEAK

W, H = 800, 480
# pansie by its Tailscale address: Pansie.local (mDNS) does not resolve on every network the deck joins (2026-09-27)
WORKER = os.environ.get("GAUGE_GPS_URL", "http://100.124.191.33:8090/sensors")
INGEST = "http://127.0.0.1:8002"
SKYVIPER = "/dev/shm/c5-camera/latest.jpg"
PICAM = "/dev/shm/pi-camera/latest.jpg"
V3D = glob.glob("/sys/devices/platform/axi/*.v3d/gpu_stats")
RED = (235, 80, 80)


# ---------------------------------------------------------------- data
class Collector(threading.Thread):
    def __init__(self, token_fn):
        super().__init__(daemon=True); self.token_fn = token_fn
        self.data = {"sys": {}, "gps": None, "gps_err": "starting", "label": None}
        self._cpu = None; self._gpu = None

    def _cpu_pct(self):
        with open("/proc/stat") as f: v = [int(x) for x in f.readline().split()[1:]]
        idle, total = v[3] + v[4], sum(v)
        prev, self._cpu = self._cpu, (idle, total)
        if not prev or total == prev[1]: return None
        return 100.0 * (1 - (idle - prev[0]) / (total - prev[1]))

    def _gpu_pct(self):
        if not V3D: return None
        rows = [l.split() for l in open(V3D[0]).read().splitlines()[1:] if l.strip()]
        now = {r[0]: (int(r[1]), int(r[3])) for r in rows}
        prev, self._gpu = self._gpu, now
        if not prev: return None
        best = 0.0
        for q, (ts, rt) in now.items():
            if q in prev and ts > prev[q][0]: best = max(best, (rt - prev[q][1]) / (ts - prev[q][0]))
        return min(100.0, best * 100)

    def _sys(self):
        mem = {}
        for l in open("/proc/meminfo"):
            k, v = l.split(":", 1); mem[k] = int(v.split()[0])
        st = os.statvfs("/")
        try: temp = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
        except OSError: temp = None
        return {"cpu": self._cpu_pct(), "gpu": self._gpu_pct(), "load": os.getloadavg()[0], "temp": temp,
                "mem_used": (mem["MemTotal"] - mem["MemAvailable"]) / 1048576.0, "mem_total": mem["MemTotal"] / 1048576.0,
                "disk_used": (st.f_blocks - st.f_bfree) * st.f_frsize / 1e9, "disk_total": st.f_blocks * st.f_frsize / 1e9,
                "cores": os.cpu_count()}

    def _get(self, url, headers=None, timeout=1.5):
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as r: return json.load(r)

    def run(self):
        n = 0
        while True:
            try: self.data["sys"] = self._sys()
            except Exception: pass
            if n % 2 == 0:                                       # the network parts every 2 s
                try:
                    g = self._get(WORKER).get("gps"); self.data["gps"] = g; self.data["gps_err"] = None if g else "no GPS in the UNO Q's report"
                except Exception as e: self.data["gps_err"] = "UNO Q not reachable"
                try:
                    since = int((time.time() - 30) * 1000)
                    lab = self._get("%s/api/health/samples?type=room_people&from=%d" % (INGEST, since), {"X-Deck-Token": self.token_fn()})
                    x = json.loads(lab[-1]["extra"] or "{}") if lab else {}
                    self.data["label"] = {"people": lab[-1]["value"] if lab else None, "t": lab[-1]["t_start"] / 1000 if lab else None,
                                          "per_camera": x.get("per_camera") or {}, "moving": x.get("moving")}
                except Exception: self.data["label"] = None
                try:                                              # the watch, and the camera's own vitals (camera_vitals.py, hourly)
                    def newest(typ, hours):
                        r = self._get("%s/api/health/samples?type=%s&from=%d" % (INGEST, typ, int((time.time() - hours * 3600) * 1000)),
                                      {"X-Deck-Token": self.token_fn()})
                        return r[-1] if r else None
                    w, cr, ch = newest("heart_rate", 2), newest("camera_resp_rate", 6), newest("camera_heart_rate", 6)
                    conf = lambda r: float(json.loads(r["extra"] or "{}").get("conf", 0)) if r else 0.0
                    self.data["refs"] = {"watch": w["value"] if w else None, "watch_t": w["t_start"] / 1000 if w else None,
                                         "cam_rr": cr["value"] if cr else None, "cam_rr_conf": conf(cr), "cam_t": cr["t_start"] / 1000 if cr else None,
                                         "cam_hr": ch["value"] if ch else None, "cam_hr_conf": conf(ch)}
                except Exception: self.data["refs"] = None
            n += 1; time.sleep(1.0)


# ---------------------------------------------------------------- drawing
def card(d, box, title, color):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, radius=10, fill=PANEL)
    d.rectangle((x0, y0 + 10, x0 + 4, y1 - 10), fill=color)
    d.text((x0 + 14, y0 + 7), title, font=font(13, True), fill=DIM)


def bar(d, x, y, w, frac, color, h=7):
    d.rounded_rectangle((x, y, x + w, y + h), radius=3, fill=LINE)
    if frac and frac > 0: d.rounded_rectangle((x, y, x + max(h, int(w * min(frac, 1.0))), y + h), radius=3, fill=color)


def level(frac):                                         # green / amber / red by how full
    return GREEN if frac < 0.7 else AMBER if frac < 0.9 else RED


def metric(d, x, y, w, label, value_text, frac, color=None):
    d.text((x, y), label, font=font(12), fill=FAINT)
    d.text((x + w, y - 2), value_text, font=font(14, True), fill=TEXT, anchor="ra")
    bar(d, x, y + 17, w, frac, color or level(frac or 0))


def camera(img, d, box, path, title, max_age=5.0):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, radius=10, fill=PANEL)
    bw, bh = x1 - x0 - 8, y1 - y0 - 26
    note = None
    try:
        age = time.time() - os.path.getmtime(path)
        im = Image.open(path).convert("RGB")
        if age > max_age: note = "no new frame for %d s" % age
        elif ImageStat.Stat(im.convert("L").resize((32, 24))).mean[0] < 6: note = "dark - lens covered or no light"
        im.thumbnail((bw, bh))
        img.paste(im, (x0 + 4 + (bw - im.width) // 2, y0 + 22 + (bh - im.height) // 2))
    except OSError:
        note = "no camera"
    d.text((x0 + 8, y0 + 5), title, font=font(12, True), fill=DIM)
    if note:
        d.rectangle((x0 + 4, y1 - 22, x1 - 4, y1 - 4), fill=(0, 0, 0))
        d.text(((x0 + x1) // 2, y1 - 13), note, font=font(11), fill=AMBER, anchor="mm")


# the spectrum's history: one row per new CSI window (the dashboard's frame count moves), shared by every render in this process
_spec = {"rows": collections.deque(maxlen=60), "frames": None, "peak": None, "scale": 1.0}
# waterfall colours: dark -> teal -> amber -> white
_STOPS = [(0.0, (14, 18, 24)), (0.35, (20, 110, 120)), (0.65, (46, 196, 182)), (0.85, (240, 170, 60)), (1.0, (255, 250, 235))]
_PAL = []
for _i in range(256):
    _f = _i / 255.0
    for (_a, _ca), (_b, _cb) in zip(_STOPS, _STOPS[1:]):
        if _f <= _b:
            _k = (_f - _a) / ((_b - _a) or 1); _PAL.append(tuple(int(_ca[j] + (_cb[j] - _ca[j]) * _k) for j in range(3))); break


def spectrum(img, d, box, status, live):
    """the CSI node's subcarrier amplitudes: bars + peak hold on top, waterfall below"""
    x0, y0, x1, y1 = box
    st = (status or {}).get("stats") or {}
    card(d, box, "SPECTRUM  ·  WiFi CSI%s" % ("  ch %s" % st["channel"] if live and st.get("channel") else ""), CORAL)
    amp = [float(a) for a in ((status or {}).get("amp") or [])] if live else []
    sp = _spec
    if amp:
        frames = st.get("n_frames_total")
        if frames != sp["frames"] or not sp["rows"]:
            sp["frames"] = frames
            if sp["rows"] and len(sp["rows"][0]) != len(amp): sp["rows"].clear(); sp["peak"] = None
            sp["rows"].appendleft(amp)
            top = sorted(a for r in sp["rows"] for a in r)
            sp["scale"] = max(1e-6, top[int(0.98 * (len(top) - 1))])        # 98th percentile: a few spikes do not flatten the rest
            sp["peak"] = amp[:] if sp["peak"] is None else [max(a, pk - sp["scale"] * 0.02) for a, pk in zip(amp, sp["peak"])]
    if not amp or not sp["rows"]:
        d.text(((x0 + x1) // 2, (y0 + y1) // 2 - 8), "no CSI from the node" if status else "CSI dashboard not reachable",
               font=font(15), fill=DIM, anchor="mm")
        d.text(((x0 + x1) // 2, (y0 + y1) // 2 + 14), "the spectrum appears when the C5 sends CSI", font=font(11), fill=FAINT, anchor="mm")
        return
    n, sc = len(amp), sp["scale"]
    gx0, gx1 = x0 + 14, x1 - 10
    # bars (y0+26 .. y0+120) with the peak line
    by0, by1 = y0 + 28, y0 + 118
    d.line((gx0, by1, gx1, by1), fill=LINE)
    bw = (gx1 - gx0) / n
    for i, a in enumerate(amp):
        f = min(1.0, a / sc); bx = gx0 + i * bw
        if f > 0.01: d.rectangle((bx, by1 - f * (by1 - by0), bx + max(1.0, bw - 1), by1), fill=_PAL[int(60 + f * 195)])
    pk = sp["peak"] or amp
    d.line([(gx0 + (i + 0.5) * bw, by1 - min(1.0, a / sc) * (by1 - by0)) for i, a in enumerate(pk)], fill=TEXT, width=1)
    # waterfall (newest row on top)
    wy0, wy1 = by1 + 6, y1 - 20
    rows = list(sp["rows"])
    wf = Image.new("P", (n, len(rows))); wf.putpalette([c for rgb in _PAL for c in rgb])
    wf.putdata([min(255, int(255 * min(1.0, a / sc))) for r in rows for a in r])
    img.paste(wf.convert("RGB").resize((int(gx1 - gx0), wy1 - wy0), Image.NEAREST), (gx0, wy0))
    d.text((gx0, y1 - 16), "subcarrier 1", font=font(10), fill=FAINT)
    d.text(((gx0 + gx1) // 2, y1 - 16), "%d subcarriers  ·  %d windows  ·  %.0f dBm" % (n, len(rows), st.get("rssi", 0)),
           font=font(10), fill=FAINT, anchor="ma")
    d.text((gx1, y1 - 16), str(n), font=font(10), fill=FAINT, anchor="ra")


def render(status, col, now=None):
    img = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(img)
    now = now or time.localtime(); s = col.data.get("sys") or {}; g = col.data.get("gps"); lab = col.data.get("label")
    # header
    d.text((14, 8), "DECKHUB", font=font(18, True), fill=TEAL)
    d.text((132, 13), "the deck at a glance", font=font(12), fill=FAINT)
    d.text((W - 14, 8), time.strftime("%H:%M:%S", now), font=font(18, True), fill=TEXT, anchor="ra")
    d.line((14, 34, W - 14, 34), fill=LINE)

    # SYSTEM (x 8..392, y 42..178)
    card(d, (8, 42, 392, 178), "SYSTEM  ·  Pi 5", TEAL)
    cpu, gpu = s.get("cpu"), s.get("gpu")
    metric(d, 24, 64, 170, "CPU (%d cores)" % (s.get("cores") or 4), "--" if cpu is None else "%.0f%%" % cpu, (cpu or 0) / 100)
    metric(d, 210, 64, 170, "GPU (V3D)", "--" if gpu is None else "%.0f%%" % gpu, (gpu or 0) / 100)
    mu, mt = s.get("mem_used", 0), s.get("mem_total", 1)
    metric(d, 24, 100, 170, "memory", "%.1f / %.0f GB" % (mu, mt), mu / mt)
    du, dt = s.get("disk_used", 0), s.get("disk_total", 1)
    metric(d, 210, 100, 170, "SSD", "%.0f / %.0f GB" % (du, dt), du / dt)
    t = s.get("temp")
    metric(d, 24, 136, 170, "CPU temp", "--" if t is None else "%.0f °C" % t, ((t or 0) - 30) / 55)
    ld = s.get("load", 0)
    metric(d, 210, 136, 170, "load (1 min)", "%.2f" % ld, ld / max(1, s.get("cores") or 4))

    # GPS (x 8..392, y 186..318)
    card(d, (8, 186, 392, 318), "GPS  ·  UNO Q", AMBER)
    if not g:
        d.text((24, 216), col.data.get("gps_err") or "no data", font=font(16), fill=DIM)
    else:
        fix = g.get("fix", -1)
        state, c = ("FIX", GREEN) if fix and fix > 0 else ("searching", AMBER) if fix == 0 else ("no data", FAINT)
        d.text((24, 208), state, font=font(22, True), fill=c)
        vis = g.get("visible")
        d.text((180, 208), "%d used · %s heard" % (g.get("sats", 0), "-" if vis is None or vis < 0 else vis), font=font(14), fill=TEXT)
        d.text((180, 228), "best signal %s dB-Hz" % (g.get("best_cno") if g.get("best_cno") else "-"), font=font(12), fill=DIM)
        if fix and fix > 0:
            d.text((24, 250), "%.5f, %.5f" % (g.get("lat", 0), g.get("lon", 0)), font=font(17, True), fill=TEXT)
            d.text((24, 274), "%.0f ft  ·  %.1f mph  ·  course %.0f°" % (g.get("alt_ft", 0), g.get("mph", 0), g.get("course", 0)),
                   font=font(13), fill=DIM)
        else:
            lk = g.get("lock") or {}; ago = lk.get("since_fix_s")
            d.text((24, 256), "position appears with a fix" if not lk else "no fix yet since the worker started" if ago is None else
                   "last fix %s ago  ·  fix %.0f %% of the last hour" % ("%.0f min" % (ago / 60) if ago < 5400 else "%.1f h" % (ago / 3600),
                                                                      lk.get("fix_pct_1h", 0)), font=font(13), fill=FAINT)
        hd = g.get("heading_true", g.get("heading", -1))            # deckworker 0.2+: calibrated, declination added, cardinal
        cal = "true" if g.get("heading_cal") else "uncalibrated"
        d.text((24, 296), "compass %s  %s" % (g.get("compass", "-"), "--" if hd is None or hd < 0 else
               "%.0f° %s (%s)" % (hd, g.get("cardinal", ""), cal)), font=font(12), fill=TEXT if g.get("heading_cal") else FAINT)

    # CSI (x 8..392, y 326..472)
    card(d, (8, 326, 392, 472), "CSI  ·  ESP32-C5", CORAL)
    live = sensing_panel.is_live(status); st = (status or {}).get("stats") or {}; pres = (status or {}).get("presence") or {}
    vit = (status or {}).get("vitals") or {}
    if not live:
        d.text((24, 356), "no CSI from the node" if status else "CSI dashboard not reachable", font=font(16), fill=DIM)
    else:
        occ = bool(pres.get("occupied")); reason = pres.get("reason") or ""
        d.text((24, 348), "OCCUPIED" if occ else "EMPTY", font=font(20, True), fill=GREEN if occ else DIM)
        d.text((150, 352), {"motion": "someone moving", "breathing": "still, breathing"}.get(reason, reason), font=font(13), fill=DIM)
        d.text((24, 376), "%.0f pkt/s · %.0f dBm · ch %s · %s subcarriers" % (st.get("packet_rate", 0), st.get("rssi", 0),
               st.get("channel", "?"), st.get("n_sub", "?")), font=font(12), fill=FAINT)
        moving = occ and reason == "motion"            # no rates while moving, and none for an empty room
        for i, (name, key, unit, colr) in enumerate((("breathing", "respiration", "/min", TEAL), ("heart", "heart", "bpm", CORAL))):
            e = vit.get(key) or {}; rate, conf = e.get("rate_bpm"), float(e.get("confidence") or 0)
            x = 24 + i * 182
            val = "--" if not occ or moving or rate is None or conf < WEAK else "%.0f" % rate
            vc = FAINT if val == "--" else (colr if conf >= SOLID else tuple(int(v * 0.6) for v in colr))
            d.text((x, 396), name, font=font(12), fill=FAINT)
            d.text((x, 410), val, font=font(24, True), fill=vc)
            d.text((x + 50, 420), unit + ("  uncertain" if val != "--" and conf < SOLID else ""), font=font(11), fill=DIM)
            bar(d, x, 442, 160, conf, colr, 5)
        vals = ((status or {}).get("waveform") or {}).get("values") or []
        if len(vals) > 2:
            vals = vals[-200:]; lo, hi = min(vals), max(vals); sp = (hi - lo) or 1.0
            pts = [(24 + i * (352 / (len(vals) - 1)), 466 - (v - lo) / sp * 14) for i, v in enumerate(vals)]
            d.line(pts, fill=TEAL if not moving else FAINT, width=1)

    # SPECTRUM (x 400..792, y 42..272) - where the SkyViper window was until 2026-09-29
    spectrum(img, d, (400, 42, 792, 272), status, live)
    camera(img, d, (400, 280, 596, 424), PICAM, "PI 5 · ultrawide")
    card(d, (604, 280, 792, 424), "VISION  ·  home PC", GREEN)
    if lab and lab.get("t") and time.time() - lab["t"] < 30:
        p = int(lab.get("people") or 0); pc = lab.get("per_camera") or {}
        d.text((618, 302), "%d %s" % (p, "person" if p == 1 else "people"), font=font(22, True), fill=GREEN if p else DIM)
        d.text((618, 332), "ultrawide %s" % pc.get("pi-ultrawide", "-"), font=font(11), fill=DIM)
        mv = lab.get("moving")
        d.text((618, 352), "moving" if mv else "still" if mv is not None else "motion -", font=font(13, True),
               fill=AMBER if mv else DIM)
        d.text((618, 372), "%d s ago" % (time.time() - lab["t"]), font=font(11), fill=FAINT)
    else:
        d.text((618, 306), "no vision labels", font=font(15), fill=DIM)
        d.text((618, 330), "(home PC off?)", font=font(12), fill=FAINT)
    # the other references: the watch, and the camera's own vitals (lag: camera_vitals runs hourly on the home PC)
    refs = col.data.get("refs") or {}
    ago = lambda t: "" if not t else " %dm" % ((time.time() - t) / 60) if time.time() - t < 5400 else " %dh" % ((time.time() - t) / 3600)
    if refs.get("watch") is not None:
        d.text((618, 388), "watch %.0f bpm%s" % (refs["watch"], ago(refs.get("watch_t"))), font=font(11),
               fill=CORAL if time.time() - (refs.get("watch_t") or 0) < 600 else FAINT)
    if refs.get("cam_rr") is not None:
        d.text((618, 404), "cam br %.0f (%.0f%%)  hr %s (%.0f%%)" % (refs["cam_rr"], 100 * refs["cam_rr_conf"],
               "-" if refs.get("cam_hr") is None else "%.0f" % refs["cam_hr"], 100 * refs.get("cam_hr_conf", 0)),
               font=font(10), fill=TEAL if refs["cam_rr_conf"] >= 0.5 else FAINT)
    # feeds: one light each
    d.rounded_rectangle((400, 432, 792, 472), radius=10, fill=PANEL)
    feeds = []
    for name, path in (("Pi cam", PICAM),):
        try: ok = time.time() - os.path.getmtime(path) < 5
        except OSError: ok = False
        feeds.append((name, GREEN if ok else RED))
    ok_v = bool(lab and lab.get("t") and time.time() - lab["t"] < 30)
    feeds += [("CSI", GREEN if live else RED), ("GPS", GREEN if g else RED), ("vision", GREEN if ok_v else AMBER)]
    x = 412
    for name, c in feeds:
        d.ellipse((x, 446, x + 10, 456), fill=c); d.text((x + 15, 444), name, font=font(12), fill=TEXT)
        x += 22 + int(d.textlength(name, font=font(12))) + 14
    d.text((W - 14, 474), "WiFi sensing estimates - not medical", font=font(9), fill=FAINT, anchor="rs")
    return img
