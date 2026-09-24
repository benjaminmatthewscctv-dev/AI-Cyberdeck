"""The deck dashboard for the gauge (800x480): deckhub's system load, the GPS on the UNO Q, the WiFi sensing, and small live windows
from both cameras - everything the deck knows on one page.

  SYSTEM   CPU (all cores, from /proc/stat), GPU (the Pi 5's V3D: busiest queue's share of time, from gpu_stats), memory, CPU
           temperature, SSD use, load
  GPS      from the UNO Q's worker (Pansie.local:8090/sensors): fix, satellites used/heard, strongest signal, position (only with a
           fix), altitude, speed, compass heading
  CSI      from csi-dash (/api/status): packet rate, RSSI, channel, presence, breathing and heart rate with confidence (same honesty
           rules as the sensing page), the breathing waveform
  CAMERAS  the SkyViper on the C5 node (/dev/shm/c5-camera) and deckhub's own ultrawide camera (/dev/shm/pi-camera), with the newest
           vision label (people from the home PC's detector, motion)
A Collector thread gathers the slow parts (network) once a second; render() only draws.
"""
import glob, io, json, os, socket, threading, time, urllib.request
from PIL import Image, ImageDraw, ImageStat

import sensing_panel
from sensing_panel import font, BG, PANEL, LINE, TEXT, DIM, FAINT, TEAL, CORAL, GREEN, AMBER, SOLID, WEAK

W, H = 800, 480
WORKER = os.environ.get("GAUGE_GPS_URL", "http://Pansie.local:8090/sensors")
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
                    lab = self._get("%s/api/health/samples?type=camera_people&from=%d" % (INGEST, since), {"X-Deck-Token": self.token_fn()})
                    mot = self._get("%s/api/health/samples?type=camera_motion&from=%d" % (INGEST, since), {"X-Deck-Token": self.token_fn()})
                    self.data["label"] = {"people": lab[-1]["value"] if lab else None, "t": lab[-1]["t_start"] / 1000 if lab else None,
                                          "src": lab[-1]["src"] if lab else "", "motion": mot[-1]["value"] if mot else None,
                                          "posture": (json.loads(lab[-1]["extra"] or "{}").get("posture") if lab else None)}
                except Exception: self.data["label"] = None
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
            d.text((24, 256), "position appears with a fix", font=font(13), fill=FAINT)
        hd = g.get("heading", -1)
        d.text((24, 296), "compass %s  %s" % (g.get("compass", "-"), "--" if hd is None or hd < 0 else "%.0f° (uncalibrated)" % hd),
               font=font(12), fill=FAINT)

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

    # CAMERAS (x 400..792)
    camera(img, d, (400, 42, 580, 360), SKYVIPER, "SKYVIPER · C5 node")
    camera(img, d, (588, 42, 792, 208), PICAM, "PI 5 · ultrawide")
    # vision label under the NoIR window
    card(d, (588, 216, 792, 360), "VISION  ·  home PC", GREEN)
    if lab and lab.get("t") and time.time() - lab["t"] < 30:
        p = lab.get("people")
        d.text((604, 240), "%d %s" % (p, "person" if p == 1 else "people"), font=font(22, True), fill=GREEN if p else DIM)
        d.text((604, 270), "posture: %s" % (lab.get("posture") or "-"), font=font(12), fill=DIM)
        m = lab.get("motion")
        d.text((604, 288), "motion %s%s" % ("-" if m is None else "%.1f" % m, "  (moving)" if m is not None and m > 4 else ""), font=font(12), fill=DIM)
        d.text((604, 306), "from %s, %d s ago" % (lab.get("src") or "?", time.time() - lab["t"]), font=font(11), fill=FAINT)
    else:
        d.text((604, 246), "no vision labels", font=font(15), fill=DIM)
        d.text((604, 270), "(home PC off?)", font=font(12), fill=FAINT)
    # footer strip: what feeds what
    d.rounded_rectangle((400, 368, 792, 472), radius=10, fill=PANEL)
    d.text((414, 376), "FEEDS", font=font(13, True), fill=DIM)
    lines = [("SkyViper", SKYVIPER, 5), ("Pi camera", PICAM, 5)]
    for i, (name, path, mx) in enumerate(lines):
        try: age = time.time() - os.path.getmtime(path); ok = age < mx
        except OSError: age, ok = None, False
        d.ellipse((414, 400 + i * 20, 424, 410 + i * 20), fill=GREEN if ok else RED)
        d.text((432, 398 + i * 20), "%s  %s" % (name, "live" if ok else "stale" if age else "missing"), font=font(12), fill=TEXT)
    d.ellipse((414, 440, 424, 450), fill=GREEN if live else RED)
    d.text((432, 438), "CSI node  %s" % ("live" if live else "silent"), font=font(12), fill=TEXT)
    d.ellipse((604, 400, 614, 410), fill=GREEN if g else RED)
    d.text((622, 398), "UNO Q / GPS  %s" % ("up" if g else "down"), font=font(12), fill=TEXT)
    ok_v = bool(lab and lab.get("t") and time.time() - lab["t"] < 30)
    d.ellipse((604, 420, 614, 430), fill=GREEN if ok_v else AMBER)
    d.text((622, 418), "vision labels  %s" % ("flowing" if ok_v else "paused"), font=font(12), fill=TEXT)
    d.text((W - 14, 460), "WiFi sensing estimates - not medical", font=font(10), fill=FAINT, anchor="ra")
    return img
