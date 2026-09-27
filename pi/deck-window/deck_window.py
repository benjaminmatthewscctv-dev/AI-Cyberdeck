#!/usr/bin/env python3
"""deck-window - the deck dashboard and admin panel as ordinary windows on deckhub's desktop (labwc).

  Deck Dashboard  the same page the gauge shows (deck_panel.py: system, GPS, CSI, both cameras, room label, vitals), drawn live in
                  a normal window: move it, resize it (the page scales, keeping its shape), minimize, maximize, close.
                  Header buttons:
                    Admin  opens the admin panel (below)
                    Gauge  puts the dashboard full-screen on the DiaGauge (the virtual output GAUGE-1, which gauge-display mirrors to
                           the gauge over USB - in tiles mode the gauge switches to it by itself and back to its tiles afterwards);
                           press again (or Esc) to bring the window back to the 7" screen. The window on the gauge cannot be
                           seen or clicked from the 7" screen, so launching Deck Dashboard again (taskbar or menu) brings it back
                           too: the app runs once (GtkApplication), a second launch just returns and raises the running window.
                  Keys: A admin, G gauge, F11 full screen here, Esc leave full screen.
  Deck Admin      a Chromium app window (its own profile, resizable/minimizable like any window) with the deck's web panels as tabs:
                  DeckD on the UNO Q (:8080), the CSI dashboard (:8000), the SkyViper camera (:8001) and the AI router's view of what
                  it can reach, the home PC included (:8100/health). admin.html next to this file.

  python3 deck_window.py            the dashboard (and the admin panel from its button)
  python3 deck_window.py admin      only the admin panel
Needs python3-gi (GTK 3), python3-pil, chromium - all on Raspberry Pi OS desktop. Imports deck_panel/sensing_panel from
DECK_PANEL_DIR (default ~/gauge-display, where gauge-display runs from), so the window and the gauge always draw the same page.
"""
import os, re, shutil, subprocess, sys, threading, time

import cairo

PANEL_DIR = os.path.expanduser(os.environ.get("DECK_PANEL_DIR", "~/gauge-display"))
sys.path.insert(0, PANEL_DIR)

import gi
gi.require_version("Gtk", "3.0"); gi.require_version("Gdk", "3.0"); gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

HERE = os.path.dirname(os.path.abspath(__file__))
SENSING_URL = os.environ.get("GAUGE_SENSING_URL", "http://100.100.233.56:8000/api/status")
GAUGE_OUTPUT = "GAUGE-1"
FPS = float(os.environ.get("DECK_WINDOW_FPS", "2"))
ADMIN_PROFILE = os.path.expanduser("~/.config/deck-admin-chromium")
APP_ID = "com.cyberdeck.DeckDashboard"                         # also the Wayland app id (StartupWMClass in deck-dashboard.desktop)


def log(msg): print(msg, flush=True)


def deck_token():
    for p in ("~/.config/gauge-display/token", "~/.config/health-ingest/token"):
        try:
            t = open(os.path.expanduser(p), encoding="utf-8").read().strip()
            if t: return t
        except OSError: pass
    return ""


def open_admin():
    """the admin panel in its own Chromium app window (a separate profile, so it opens as a window even when Chromium is running)"""
    exe = shutil.which("chromium") or shutil.which("chromium-browser")
    url = "file://" + os.path.join(HERE, "admin.html")
    if not exe:
        return subprocess.Popen(["xdg-open", url])
    return subprocess.Popen([exe, "--app=" + url, "--class=deck-admin", "--user-data-dir=" + ADMIN_PROFILE, "--window-size=800,440",
                             "--no-first-run", "--no-default-browser-check", "--ozone-platform=wayland"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def gauge_position():
    """(x, y) of GAUGE-1 in the desktop layout, or None when it does not exist (gauge-display creates it)"""
    try: out = subprocess.run(["wlr-randr"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError): return None
    m = re.search(r"^%s\s.*?^\s+Position:\s*(-?\d+),(-?\d+)" % re.escape(GAUGE_OUTPUT), out, re.M | re.S)
    return (int(m.group(1)), int(m.group(2))) if m else None


class Dashboard(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Deck Dashboard")
        import deck_panel, sensing_panel                       # after the path is set; the gauge's own drawing code
        self.deck_panel, self.sensing_panel = deck_panel, sensing_panel
        self.col = deck_panel.Collector(deck_token); self.col.start()
        self.status, self.pixbuf, self.on_gauge, self.fullscreen_here = None, None, False, False
        threading.Thread(target=self._fetch, daemon=True).start()

        hb = Gtk.HeaderBar(title="Deck Dashboard", show_close_button=True)
        hb.set_decoration_layout("menu:minimize,maximize,close")
        b = Gtk.Button(label="Admin"); b.set_tooltip_text("Open the admin panel (A)"); b.connect("clicked", lambda *_: open_admin())
        hb.pack_start(b)
        self.gauge_btn = Gtk.ToggleButton(label="Gauge")
        self.gauge_btn.set_tooltip_text("Show the dashboard full-screen on the DiaGauge (G)")
        self.gauge_btn.connect("toggled", self._gauge_toggled)
        hb.pack_end(self.gauge_btn)
        self.set_titlebar(hb)

        self.area = Gtk.DrawingArea(); self.area.connect("draw", self._draw)
        self.add(self.area)
        # 680x408 (the page's 5:3 at 85 %) + the header bar fits under the panel on the 800x480 screen without starting maximized
        self.set_default_size(680, 408); self.set_size_request(320, 200)
        self.connect("key-press-event", self._key)
        self.connect("window-state-event", self._state)
        GLib.timeout_add(int(1000 / FPS), self._tick)

    def _fetch(self):
        while True:
            self.status = self.sensing_panel.fetch(SENSING_URL); time.sleep(0.5)

    def _tick(self):
        try:
            img = self.deck_panel.render(self.status, self.col)
            self.pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(img.tobytes()), GdkPixbuf.Colorspace.RGB, False, 8,
                                                          img.width, img.height, img.width * 3)
            self.area.queue_draw()
        except Exception as e:
            log("render: %s" % e)
        return True

    def _draw(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        cr.set_source_rgb(0.03, 0.04, 0.05); cr.paint()
        if self.pixbuf is None: return
        pw, ph = self.pixbuf.get_width(), self.pixbuf.get_height()
        s = min(w / pw, h / ph)                                # the page keeps its 5:3 shape; bars fill the rest
        cr.translate((w - pw * s) / 2, (h - ph * s) / 2); cr.scale(s, s)
        Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_FAST if abs(s - 1) < 0.01 else cairo.FILTER_GOOD)   # sharp at 1:1, smooth scaled
        cr.paint()

    def _gauge_monitor(self):
        pos = gauge_position()
        if pos is None: return None
        disp = Gdk.Display.get_default()
        for i in range(disp.get_n_monitors()):
            g = disp.get_monitor(i).get_geometry()
            if (g.x, g.y) == pos: return i
        return None

    def _gauge_toggled(self, btn):
        if btn.get_active():
            i = self._gauge_monitor()
            if i is None:
                log("no %s output - is gauge-display running?" % GAUGE_OUTPUT)
                btn.set_tooltip_text("No %s output: gauge-display creates it (systemctl --user status gauge-display)" % GAUGE_OUTPUT)
                GLib.idle_add(btn.set_active, False); return
            self.on_gauge = True; self.fullscreen_on_monitor(self.get_screen(), i)
        elif self.on_gauge:
            self.on_gauge = False; self._home()

    def _home(self):
        """off the gauge and back onto the 7" screen. labwc restores an unfullscreened window on the output it was on (GAUGE-1),
        and a client cannot move itself between outputs, so the window is unmapped and mapped again: labwc places a new window on
        the output under the cursor, which is the 7" screen (the only one anyone can see)."""
        self.unfullscreen(); self.hide()
        GLib.timeout_add(200, lambda: (self.show_all(), self.present(), False)[-1])

    def _state(self, _w, ev):
        full = bool(ev.new_window_state & Gdk.WindowState.FULLSCREEN)
        if not full and self.on_gauge:                         # left full screen some other way (e.g. the compositor)
            self.on_gauge = False; self.gauge_btn.set_active(False)
        if not full: self.fullscreen_here = False
        return False

    def _key(self, _w, ev):
        k = Gdk.keyval_name(ev.keyval) or ""
        if k in ("a", "A"): open_admin()
        elif k in ("g", "G"): self.gauge_btn.set_active(not self.gauge_btn.get_active())
        elif k == "F11":
            if self.on_gauge: self.gauge_btn.set_active(False)
            elif self.fullscreen_here: self.fullscreen_here = False; self.unfullscreen()
            else: self.fullscreen_here = True; self.fullscreen()
        elif k == "Escape":
            if self.on_gauge: self.gauge_btn.set_active(False)
            elif self.fullscreen_here: self.fullscreen_here = False; self.unfullscreen()
        else: return False
        return True


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID); self.win = None

    def do_activate(self):
        if self.win is None:
            self.win = Dashboard(self); self.win.show_all()
        elif self.win.on_gauge:                                # launched again while on the gauge: back to the 7" screen
            self.win.gauge_btn.set_active(False)
        self.win.present()


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "admin":
        open_admin(); return
    GLib.set_prgname(APP_ID)
    App().run(sys.argv[:1])


if __name__ == "__main__":
    main()
