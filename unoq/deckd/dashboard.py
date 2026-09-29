"""Renders the 800x480 screen for the gauge with PIL. Pages: dashboard (widget grid from config.yaml), chat, sensors, gps, system.
An OTA in progress takes over the screen so remote flashing is visible on the deck itself."""
import io, os, time, math, textwrap, functools
from PIL import Image, ImageDraw, ImageFont

W, H = 800, 480
COLS, ROWS = 12, 8
_FONTS = {False: ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"],
          True: ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"],
          "mono": ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "DejaVuSansMono.ttf", "consola.ttf", "cour.ttf"]}


@functools.lru_cache(maxsize=64)
def font(size, kind=False):
    for name in _FONTS[kind]:
        try: return ImageFont.truetype(name, size)
        except OSError: pass
    return ImageFont.load_default()


class Renderer:
    def __init__(self, cfg, state, ota=None): self.cfg = cfg; self.state = state; self.ota = ota; self.av = None; self._paste = None; self._x11 = None; self._sized = None

    # ---- helpers
    @property
    def us(self): return str(self.cfg["ui"].get("units", "us")).lower() != "metric"
    def theme(self):
        t = self.cfg["themes"]; return t.get(self.state.get("ui.theme") or self.cfg["ui"]["theme"]) or next(iter(t.values()))
    def panel(self, d, box, title=None):
        x, y, w, h = box; c = self.theme()
        d.rounded_rectangle([x + 3, y + 3, x + w - 3, y + h - 3], 8, fill=c["panel"])
        if title: d.text((x + 12, y + 8), title.upper(), font=font(11, True), fill=c["dim"])
    def value(self, path, default=None): return self.state.get(path, default) if path else default
    def level_color(self, frac): c = self.theme(); return c["bad"] if frac > 0.9 else c["warn"] if frac > 0.75 else c["accent"]

    # ---- widgets: each gets (draw, pixel box, options)
    def w_stat(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, o.get("label"))
        v = self.value(o.get("source")); s = "--" if v is None else o.get("fmt", "{}").format(v)
        f = font(min(40, h // 2), True); tw = d.textlength(s, font=f)
        d.text((x + (w - tw) / 2 - 6, y + h / 2 - f.size / 2 + 4), s, font=f, fill=c["text"])
        d.text((x + (w + tw) / 2 - 2, y + h / 2 + 2), o.get("unit", ""), font=font(14), fill=c["dim"])

    def w_bar(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box)
        v = self.value(o.get("source")); frac = 0 if v is None else max(0.0, min(1.0, float(v) / float(o.get("max", 100))))
        d.text((x + 12, y + h / 2 - 9), o.get("label", ""), font=font(15, True), fill=c["text"])
        s = "--" if v is None else "%.0f%s" % (v, o.get("unit", "")); d.text((x + w - 14 - d.textlength(s, font=font(15)), y + h / 2 - 9), s, font=font(15), fill=c["text"])
        bx0, bx1 = x + 64, x + w - 70
        d.rounded_rectangle([bx0, y + h / 2 - 6, bx1, y + h / 2 + 6], 6, fill=c["bg"])
        if frac > 0.01: d.rounded_rectangle([bx0, y + h / 2 - 6, bx0 + (bx1 - bx0) * frac, y + h / 2 + 6], 6, fill=self.level_color(frac))

    def w_spark(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, o.get("label"))
        hist = self.state.history(o.get("source", ""))[-90:]; top = float(o.get("max") or (max(hist) if hist else 1) or 1)
        if len(hist) > 1:
            gx, gy, gw, gh = x + 12, y + 28, w - 24, h - 40
            pts = [(gx + i * gw / (len(hist) - 1), gy + gh - min(1.0, v / top) * gh) for i, v in enumerate(hist)]
            d.line(pts, fill=c["accent"], width=2)
            s = "%.0f" % hist[-1]; d.text((x + w - 14 - d.textlength(s, font=font(13, True)), y + 7), s, font=font(13, True), fill=c["text"])

    def w_clock(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box)
        s = time.strftime(o.get("fmt", "%H:%M:%S")); f = font(min(46, h // 2), True)
        d.text((x + (w - d.textlength(s, font=f)) / 2, y + h / 2 - f.size / 2 - 12), s, font=f, fill=c["text"])
        s = time.strftime("%a %d %b %Y"); d.text((x + (w - d.textlength(s, font=font(15))) / 2, y + h / 2 + f.size / 2 - 4), s, font=font(15), fill=c["dim"])

    def w_text(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, o.get("label"))
        s = str(o.get("text", "")) if "text" in o else str(self.value(o.get("source"), ""))
        d.multiline_text((x + 12, y + 28), "\n".join(textwrap.wrap(s, max(8, (w - 24) // 8))[: max(1, (h - 34) // 18)]), font=font(14), fill=c["text"], spacing=3)

    def w_ai(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, "assistant")
        ai = self.state.get("ai", {}); voice = self.state.get("voice", {}); status = ai.get("status", "?")
        col = {"ready": c["ok"], "thinking": c["accent"], "loading": c["warn"], "offline": c["bad"]}.get(status, c["dim"])
        pulse = 7 + (2 * math.sin(time.time() * 5) if status in ("thinking", "loading") else 0)
        d.ellipse([x + 22 - pulse, y + h / 2 + 4 - pulse, x + 22 + pulse, y + h / 2 + 4 + pulse], fill=col)
        d.text((x + 42, y + 26), "%s  ·  %s" % (ai.get("profile") or "no model", status), font=font(22, True), fill=c["text"])
        line = "%s   %.1f tok/s   voice: %s%s" % (ai.get("model_name", ""), ai.get("tokens_per_s", 0.0), voice.get("status", "idle"), "  (muted)" if voice.get("muted") else "")
        d.text((x + 42, y + 58), line.strip(), font=font(14), fill=c["dim"])
        links = self.state.get("links", {})
        for i, (name, key) in enumerate((("GAUGE", "gauge"), ("GIGA", "giga"), ("MCU", "mcu"), ("AV", "av"))):
            lx = x + w - 260 + i * 64; on = bool(links.get(key))
            d.rounded_rectangle([lx, y + 10, lx + 58, y + 28], 9, fill=c["ok"] if on else c["bg"]); f = font(10, True)
            d.text((lx + 29 - d.textlength(name, font=f) / 2, y + 13), name, font=f, fill=c["bg"] if on else c["dim"])

    def w_chat(self, d, box, o, big=False):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, None if big else "conversation")
        f = font(16 if big else 14); lh = f.size + 5; cols = int((w - 40) / (f.size * 0.56)); top = y + (10 if big else 28)
        lines = []
        for m in self.state.get("chat", [])[-12:]:
            who = {"user": "you", "assistant": "ai", "system": "··"}.get(m["role"], m["role"]); col = c["accent"] if m["role"] == "user" else c["text"] if m["role"] == "assistant" else c["dim"]
            for i, part in enumerate(t for para in m["text"].split("\n") for t in (textwrap.wrap(para, cols) or [""])): lines.append((who if i == 0 else "", part, col))
        lines = lines[-max(1, (y + h - 10 - top) // lh):]
        if not lines: d.text((x + 14, top + 4), "Hold ASK AI on the console and speak, or type:  deckctl ask \"...\"", font=f, fill=c["dim"])
        for i, (who, part, col) in enumerate(lines):
            d.text((x + 12, top + i * lh), who, font=font(f.size - 3, True), fill=c["dim"]); d.text((x + 40, top + i * lh), part, font=f, fill=col)

    def w_gps(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, "gps"); g = self.state.get("gps", {}); fix = g.get("fix", -1)
        if fix is None or fix < 0: d.text((x + 12, y + 32), "no GPS data", font=font(16), fill=c["dim"]); return
        if fix == 0:
            vis = g.get("visible"); lk = g.get("lock") or {}; ago = lk.get("since_fix_s")
            d.text((x + 12, y + 28), "searching  ·  %d used / %s heard" % (g.get("sats", 0), "-" if vis is None or vis < 0 else vis),
                   font=font(16), fill=c["warn"])
            d.text((x + 12, y + 54), "best signal %s dB-Hz  ·  last fix %s" % (g.get("best_cno") or "-", "never" if ago is None else
                   "%.0f min ago" % (ago / 60) if ago < 5400 else "%.1f h ago" % (ago / 3600)), font=font(14), fill=c["dim"])
            return
        d.text((x + 12, y + 28), "%.5f, %.5f" % (g.get("lat", 0), g.get("lon", 0)), font=font(18, True), fill=c["text"])
        line = "%d sats  ·  %.0f ft  ·  %.1f mph" % (g.get("sats", 0), g.get("alt_ft", 0), g.get("mph", 0)) if self.us else "%d sats  ·  %.0f m  ·  %.1f km/h" % (g.get("sats", 0), g.get("alt", 0), g.get("kmh", 0))
        d.text((x + 12, y + 54), line, font=font(14), fill=c["dim"])

    def w_attitude(self, d, box, o):
        x, y, w, h = box; c = self.theme(); self.panel(d, box, "attitude"); m = self.state.get("move", {})
        cx, cy, r = x + w / 2, y + h / 2 + 8, min(w, h) / 2 - 22
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c["dim"], width=2)
        if "roll" not in m: d.text((cx - 8, cy - 9), "--", font=font(15), fill=c["dim"]); return
        a = math.radians(m["roll"]); off = max(-r, min(r, m.get("pitch", 0) / 45.0 * r)); dx, dy = math.cos(a) * r * 0.9, math.sin(a) * r * 0.9
        d.line([cx - dx, cy - dy + off, cx + dx, cy + dy + off], fill=c["accent"], width=3); d.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=c["text"])

    # ---- pages
    def page_dashboard(self, d):
        cw, rh = W / COLS, H / ROWS
        for o in self.cfg.get("dashboard", []):
            fn = getattr(self, "w_" + str(o.get("type")), None); bx = o.get("box", [0, 0, 2, 2])
            if fn: fn(d, (int(bx[0] * cw), int(bx[1] * rh), int(bx[2] * cw), int(bx[3] * rh)), o)

    def header(self, d, title):
        c = self.theme(); d.text((16, 10), title, font=font(20, True), fill=c["accent"]); s = time.strftime("%H:%M")
        d.text((W - 16 - d.textlength(s, font=font(18)), 12), s, font=font(18), fill=c["dim"])

    def page_chat(self, d):
        ai = self.state.get("ai", {}); self.header(d, "CHAT · %s · %s" % (ai.get("profile", ""), ai.get("status", ""))); self.w_chat(d, (0, 40, W, H - 40), {}, big=True)

    def page_sensors(self, d):
        self.header(d, "SENSORS")
        tsrc, tunit = ("thermo.temperature_f", "F") if self.us else ("thermo.temperature", "C")
        self.w_stat(d, (0, 44, 200, 140), {"label": "temperature", "source": tsrc, "unit": tunit, "fmt": "{:.1f}"})
        self.w_stat(d, (200, 44, 200, 140), {"label": "humidity", "source": "thermo.humidity", "unit": "%", "fmt": "{:.0f}"})
        self.w_stat(d, (400, 44, 200, 140), {"label": "g-force", "source": "move.g", "unit": "g", "fmt": "{:.2f}"})
        self.w_attitude(d, (600, 44, 200, 140), {})
        self.w_spark(d, (0, 184, 400, 148), {"label": "temperature " + tunit, "source": tsrc, "max": 0})
        self.w_spark(d, (400, 184, 400, 148), {"label": "humidity", "source": "thermo.humidity", "max": 100})
        for i, (k, label) in enumerate((("move.ax", "accel x"), ("move.ay", "accel y"), ("move.az", "accel z"), ("move.roll", "roll"))):
            self.w_stat(d, (i * 200, 332, 200, 74), {"label": label, "source": k, "fmt": "{:.2f}" if i < 3 else "{:.0f}", "unit": "g" if i < 3 else "deg"})
        for i, (k, label) in enumerate((("move.gx", "gyro x"), ("move.gy", "gyro y"), ("move.gz", "gyro z"), ("move.pitch", "pitch"))):
            self.w_stat(d, (i * 200, 406, 200, 74), {"label": label, "source": k, "fmt": "{:.1f}" if i < 3 else "{:.0f}", "unit": "deg/s" if i < 3 else "deg"})

    def page_gps(self, d):
        c = self.theme(); self.header(d, "GPS"); g = self.state.get("gps", {}); self.w_gps(d, (0, 44, 480, 110), {})
        self.w_stat(d, (480, 44, 160, 110), {"label": "speed", "source": "gps.mph" if self.us else "gps.kmh", "unit": "mph" if self.us else "km/h", "fmt": "{:.1f}"})
        self.w_stat(d, (640, 44, 160, 110), {"label": "satellites", "source": "gps.sats", "fmt": "{}"})
        self.panel(d, (0, 154, W, H - 154), "heading"); cx, cy, r = 400, 322, 130
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=c["dim"], width=2)
        for i, n in enumerate("NESW"):
            a = math.radians(i * 90); d.text((cx + math.sin(a) * (r + 14) - 6, cy - math.cos(a) * (r + 14) - 9), n, font=font(16, True), fill=c["dim"])
        hd = g.get("heading_true", g.get("heading", -1))
        if hd is not None and hd >= 0:
            a = math.radians(hd)
            d.line([cx, cy, cx + math.sin(a) * r * 0.85, cy - math.cos(a) * r * 0.85], fill=c["accent"], width=5)
            d.line([cx, cy, cx - math.sin(a) * r * 0.45, cy + math.cos(a) * r * 0.45], fill=c["dim"], width=3)
            d.text((W - 24, 190), "%.0f°  %s" % (hd, g.get("cardinal", "")), font=font(28, True), fill=c["text"], anchor="ra")
            d.text((W - 24, 228), ("true (declination incl.)" if g.get("heading_cal") else "uncalibrated - needs one full turn (worker /compass/calibrate)")
                   if "heading_true" in g else "magnetic, uncalibrated", font=font(13), fill=c["dim"] if g.get("heading_cal") else c["warn"], anchor="ra")
        else:
            d.text((cx, cy), "no compass", font=font(16), fill=c["dim"], anchor="mm")
        moving = g.get("fix", 0) == 1 and (g.get("knots") or 0) > 2
        if moving:
            a = math.radians(g.get("course") or 0)
            d.line([cx, cy, cx + math.sin(a) * r, cy - math.cos(a) * r], fill=c["warn"], width=2)
            d.text((W - 24, 250), "course %.0f°" % (g.get("course") or 0), font=font(15), fill=c["warn"], anchor="ra")
        d.text((24, 190), "UTC %s   %s" % (g.get("utc", ""), g.get("date", "")), font=font(15), fill=c["dim"])
        lk = g.get("lock") or {}
        if lk:
            d.text((24, 214), "fix %s %% of the last %.0f min  ·  lost %d×" % (lk.get("fix_pct_1h", 0), (lk.get("window_s") or 0) / 60,
                   lk.get("lost", 0)), font=font(14), fill=c["dim"])

    def page_system(self, d):
        c = self.theme(); self.header(d, "SYSTEM"); s = self.state.get("sys", {}); links = self.state.get("links", {})
        for i, (label, src) in enumerate((("CPU", "sys.cpu"), ("RAM", "sys.mem"), ("DISK", "sys.disk"))): self.w_bar(d, (0, 44 + i * 56, 400, 56), {"label": label, "source": src, "unit": "%"})
        self.w_spark(d, (400, 44, 400, 168), {"label": "cpu %", "source": "sys.cpu", "max": 100})
        self.panel(d, (0, 212, W, H - 212), "links")
        rows = ["address   %s      uptime %s s      load %s      SoC %s" % (s.get("ip", "?"), s.get("uptime", "?"), s.get("load", "?"), ("%.0f F" % s["temp_f"] if self.us else "%.0f C" % s["temp"]) if "temp" in s else "?"),
                "gauge     %s %s" % ("up" if links.get("gauge") else "down", links.get("gauge_via", "")),
                "giga      %s %s   firmware %s" % ("up" if links.get("giga") else "down", links.get("giga_via", "") or "usb", links.get("giga_version", "?")),
                "mcu       %s %s" % ("up" if links.get("mcu") else "down", "" if links.get("mcu") else links.get("mcu_error", "")),
                "wifi link %s      input %s" % (links.get("net", "?"), links.get("input", "?")),
                "last OTA  %s" % self.state.get("ota.last", "-")]
        for i, r in enumerate(rows): d.text((16, 240 + i * 26), r[:96], font=font(15, "mono"), fill=c["text"])

    def _pointer(self, display):
        """X pointer position through libX11 - PIL's screen grab leaves the cursor out, and a mouse you cannot see is unusable"""
        import ctypes, ctypes.util
        if self._x11 is None:
            lib = ctypes.CDLL(ctypes.util.find_library("X11")); lib.XOpenDisplay.restype = ctypes.c_void_p
            dpy = ctypes.c_void_p(lib.XOpenDisplay(display.encode()))
            if not dpy.value: raise OSError("cannot open " + display)
            self._x11 = (lib, dpy, ctypes.c_ulong(lib.XDefaultRootWindow(dpy)))
        lib, dpy, root = self._x11
        rr = ctypes.c_ulong(); cr = ctypes.c_ulong(); rx = ctypes.c_int(); ry = ctypes.c_int()
        wx = ctypes.c_int(); wy = ctypes.c_int(); mask = ctypes.c_uint()
        lib.XQueryPointer(dpy, root, ctypes.byref(rr), ctypes.byref(cr), ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask))
        return rx.value, ry.value, mask.value

    def _grab_desktop(self, display):
        """The deck's own desktop. X11 hands it over through PIL; Wayland (the Pi 5 runs labwc) has no such call, so grim is used -
        it speaks the wlroots screencopy protocol that labwc implements."""
        import io, subprocess
        if str(display).startswith("wayland") or os.environ.get("DECK_WAYLAND"):
            env = dict(os.environ, WAYLAND_DISPLAY=str(display), XDG_RUNTIME_DIR=os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()))
            r = subprocess.run(["grim", "-t", "ppm", "-"], capture_output=True, timeout=10, env=env)
            if r.returncode != 0 or not r.stdout: raise OSError((r.stderr or b"grim failed").decode()[:120])
            return Image.open(io.BytesIO(r.stdout))
        from PIL import ImageGrab
        return ImageGrab.grab(xdisplay=display)

    def page_desktop(self, d):
        """the deck's own desktop, scaled onto the display. The GIGA's keyboard and trackpad already drive that session."""
        c = self.theme(); display = self.cfg["ui"].get("desktop_display", ":0")
        try:
            from PIL import ImageDraw as ID
            size = str(self.cfg["ui"].get("desktop_size") or "")
            if size and size != self._sized and not str(display).startswith("wayland"):
                os.system("DISPLAY=%s xrandr --fb %s >/dev/null 2>&1" % (display, size)); self._sized = size   # 5:3 fills the panel with nothing cropped
            scr = self._grab_desktop(display)
            if scr.mode != "RGB": scr = scr.convert("RGB")
            scale = min(W / scr.width, H / scr.height)
            out = scr.resize((max(1, int(scr.width * scale)), max(1, int(scr.height * scale))), Image.BILINEAR)
            try:
                if str(display).startswith("wayland"): raise NotImplementedError   # grim already includes the cursor
                px, py, mask = self._pointer(display)
                cx, cy = int(px * scale), int(py * scale); g = ID.Draw(out)
                g.polygon([(cx, cy), (cx, cy + 17), (cx + 5, cy + 13), (cx + 9, cy + 20), (cx + 12, cy + 18), (cx + 8, cy + 11), (cx + 14, cy + 11)], fill="#ffffff", outline="#000000")
                if mask & 0x700: g.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], outline="#3cc8be", width=3)      # a button is down
            except Exception: pass
            self._paste = (out, ((W - out.width) // 2, (H - out.height) // 2))
        except Exception as e:
            self.header(d, "DESKTOP")
            msg = str(e)
            if "get_image" in msg or "error 8" in msg:      # the session exists but its console is in the background: X refuses GetImage
                d.text((16, 70), "the desktop session is not on the active console", font=font(17, True), fill=c["warn"])
                d.text((16, 104), "Something (a lock screen or a second login) took the console.", font=font(15), fill=c["text"])
                d.text((16, 132), "Bring it back with:", font=font(15), fill=c["text"])
                d.text((16, 164), "sudo chvt 7", font=font(20, "mono"), fill=c["accent"])
                d.text((16, 210), "X says: " + msg[:70], font=font(13, "mono"), fill=c["dim"])
                return
            d.text((16, 70), "cannot capture the X desktop:", font=font(16), fill=c["bad"])
            d.multiline_text((16, 96), "\n".join(textwrap.wrap(msg, 70)[:3]), font=font(14, "mono"), fill=c["dim"], spacing=4)
            d.text((16, 170), "The desktop exists but nobody is logged in graphically.", font=font(15), fill=c["text"])
            d.text((16, 196), "Enable auto-login once (needs the owner's password):", font=font(15), fill=c["text"])
            d.text((16, 226), "sudo sed -i 's/^#*autologin-user=.*/autologin-user=arduino/;" , font=font(13, "mono"), fill=c["accent"])
            d.text((16, 246), "  s/^#*autologin-session=.*/autologin-session=xfce/' \\", font=font(13, "mono"), fill=c["accent"])
            d.text((16, 266), "  /etc/lightdm/lightdm.conf && sudo systemctl restart lightdm", font=font(13, "mono"), fill=c["accent"])

    def page_camera(self, d):
        c = self.theme(); self.header(d, "CAMERA")
        try:
            import io
            frame = Image.open(io.BytesIO(self.av.jpeg(max_age=0.3))).convert("RGB"); frame.thumbnail((W, H - 44))
            self._paste = (frame, ((W - frame.width) // 2, 44 + (H - 44 - frame.height) // 2))
        except Exception as e: d.text((16, 60), "camera offline (%s)" % e, font=font(16), fill=c["dim"])

    def page_ota(self, d):
        c = self.theme(); self.header(d, "UPDATING  " + str(self.state.get("ota.target", "")).upper())
        for i, line in enumerate(self.ota.lines[-16:]): d.text((16, 52 + i * 25), line[:94], font=font(15, "mono"), fill=c["text"])

    def render(self):
        img = Image.new("RGB", (W, H), self.theme()["bg"]); d = ImageDraw.Draw(img)
        page = "ota" if self.ota and self.ota.busy else (self.state.get("ui.page") or self.cfg["ui"]["start_page"])
        self._paste = None; getattr(self, "page_" + page, self.page_dashboard)(d)
        if self._paste: img.paste(*self._paste)
        toast = self.state.get("ui.toast")
        if toast and time.time() - toast[1] < 3:
            c = self.theme(); f = font(18, True); tw = d.textlength(toast[0], font=f)
            d.rounded_rectangle([W / 2 - tw / 2 - 18, H - 58, W / 2 + tw / 2 + 18, H - 18], 12, fill=c["accent"]); d.text((W / 2 - tw / 2, H - 49), toast[0], font=f, fill=c["bg"])
        return img
