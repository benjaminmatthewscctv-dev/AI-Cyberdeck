"""Radar detector section of the GIGA front display: one normalised picture of the detector, a detail feed, and the touch verbs.

The bridge (stats_sources.radar in config.yaml) can publish any JSON; whatever it calls things, this module reads the usual names
(band / freq / strength / direction / alert / mode / muted), flattened under radar.* by stats.py. From that it keeps:

  radar_view.*   band, freq_ghz, strength (0-100), direction, alert, mode, muted, source (live | offline | none), last_alert, count,
                 history (newest first)                                  - the same picture the web dashboard and deckctl see
  Y lines        Y,<key>,<value> to the GIGA, only what changed: band freq str dir alert age count mute mode src h0..h3

Touch verbs from the GIGA (E,RADAR,<verb>):  MUTE toggles the mute flag (and POSTs to radar.mute_url when one is configured),
TEST shows a simulated Ka alert for 12 s so the page can be checked without a detector, CLEAR empties the history.
"""
import json, re, threading, time, urllib.request

HISTORY = 4
KEYS = ("band", "freq", "str", "dir", "alert", "age", "count", "mute", "mode", "src") + tuple("h%d" % i for i in range(HISTORY))
BANDS = {"X": "X", "K": "K", "KA": "Ka", "LASER": "Laser", "L": "Laser", "KU": "Ku", "POP": "POP"}


def _num(v):
    try: return float(v)
    except (TypeError, ValueError): return None


def strength_pct(v):
    """0-9 bars, 0-1 fractions, 0-100 percentages or dBm -> 0..100"""
    x = _num(v)
    if x is None: return 0
    if x < 0: x = max(0.0, min(100.0, (x + 100) * 2))                   # -100..-50 dBm -> 0..100
    elif x <= 1.0: x *= 100
    elif x <= 9.0: x = x * 100 / 9
    return int(round(max(0.0, min(100.0, x))))


def normalize(get, prefix="radar"):
    """live state (flattened bridge JSON under radar.*) -> plain dict; every field present"""
    g = lambda *names: next((get("%s.%s" % (prefix, n)) for n in names if get("%s.%s" % (prefix, n)) not in (None, "")), None)
    band = str(g("band", "type") or "").strip().upper()
    freq = _num(g("freq", "frequency", "freq_ghz", "ghz"))
    if freq is not None and freq > 1000: freq /= 1000.0                     # MHz -> GHz
    alert = g("alert", "alarm", "message", "warning")
    if isinstance(alert, bool): alert = "ALERT" if alert else ""
    alert = str(alert or "").strip()
    return {"band": BANDS.get(band, band[:5]) if band else "", "freq_ghz": round(freq, 3) if freq is not None else None,
            "strength": strength_pct(g("strength", "level", "signal", "bars", "rssi")),
            "direction": str(g("direction", "dir") or "").strip().lower()[:6], "alert": alert[:40],
            "mode": str(g("mode") or "").strip()[:10], "muted": bool(g("muted", "mute") or False)}


class RadarModel:
    def __init__(self, cfg, state):
        self.cfg = cfg; self.state = state; self.lock = threading.Lock()
        self.history = []; self.count = 0; self.last_alert = 0.0; self.muted = False
        self.test_until = 0.0; self._alert_key = None; self._day = time.strftime("%j")

    # ---- the picture
    def view(self, now=None):
        now = now or time.time()
        get = self.state.get
        src_cfg = (self.cfg.get("stats_sources") or {}).get("radar") or {}
        configured = bool(src_cfg.get("url"))
        v = normalize(get)
        if now < self.test_until:
            v.update({"band": "Ka", "freq_ghz": 34.7, "strength": min(100, 40 + int((self.test_until - now) * 5)), "direction": "front",
                      "alert": "TEST Ka 34.7 GHz", "mode": v["mode"] or "test"}); source = "test"
        elif not configured: source = "none"
        elif get("radar.ok") is False: source = "offline"
        else: source = "live"
        if time.strftime("%j") != self._day: self._day = time.strftime("%j"); self.count = 0
        key = (v["band"], v["freq_ghz"]) if v["alert"] or (v["band"] and v["strength"] > 0) else None
        if key and key != self._alert_key:
            self.count += 1; self.last_alert = now
            with self.lock:
                self.history.insert(0, {"t": now, "band": v["band"] or "?", "freq_ghz": v["freq_ghz"], "strength": v["strength"]})
                del self.history[HISTORY:]
        elif key: self.last_alert = now
        self._alert_key = key
        v["muted"] = self.muted or v["muted"]
        v.update({"source": source, "last_alert": self.last_alert, "count": self.count, "history": list(self.history)})
        return v

    def lines(self, view, previous=None):
        """the D lines for the GIGA: all of them when previous is None, otherwise only the ones that changed. Returns (lines, sent-dict)"""
        now = time.time()
        d = {"band": view["band"] or "--", "freq": "%.3f" % view["freq_ghz"] if view["freq_ghz"] is not None else "--",
             "str": str(view["strength"]), "dir": view["direction"] or "--", "alert": view["alert"],
             "age": str(int(now - view["last_alert"])) if view["last_alert"] else "--", "count": str(view["count"]),
             "mute": "1" if view["muted"] else "0", "mode": view["mode"] or "--", "src": view["source"]}
        for i in range(HISTORY):
            if i < len(view["history"]):
                h = view["history"][i]; d["h%d" % i] = "%s %s %d%% %ds ago" % (h["band"], "%.3f GHz" % h["freq_ghz"] if h["freq_ghz"] is not None else "", h["strength"], int(now - h["t"]))
            else: d["h%d" % i] = ""
        out = ["Y,%s,%s" % (k, str(d[k]).replace(",", " ").replace("\n", " ")[:40]) for k in KEYS if previous is None or previous.get(k) != d[k]]
        return out, d

    def tick(self):
        v = self.view()
        self.state.set("radar_view", {k: v[k] for k in ("band", "freq_ghz", "strength", "direction", "alert", "mode", "muted", "source", "last_alert", "count")})
        self.state.set("radar_view.history", [dict(h) for h in v["history"]])
        return v

    # ---- touch verbs from the GIGA
    def event(self, verb):
        verb = (verb or "").strip().upper()
        if verb == "MUTE":
            self.muted = not self.muted
            url = str((self.cfg.get("radar") or {}).get("mute_url") or "")
            if url: threading.Thread(target=self._post, args=(url, {"muted": self.muted}), daemon=True).start()
            return "radar muted" if self.muted else "radar unmuted"
        if verb == "TEST": self.test_until = time.time() + 12; return "radar test alert"
        if verb == "CLEAR":
            with self.lock: self.history.clear()
            self.count = 0; self.last_alert = 0.0; self._alert_key = None; self.test_until = 0.0; return "radar history cleared"
        return ""

    @staticmethod
    def _post(url, body):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=3).read()
        except Exception: pass
