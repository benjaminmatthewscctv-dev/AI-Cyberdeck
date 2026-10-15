"""The GIGA Display Shield's STATS pages: deckd decides what the front display shows.

config.yaml "stats:" lists up to 4 pages of 8 tiles. Every tile names a dotted path into the live state (the same paths the gauge
dashboard uses: gps.sats, sys.cpu, thermo.humidity, ...), a format, a unit and colour thresholds. Once a second this thread turns
them into short strings and sends only the tiles that changed to the GIGA as  X,<page>,<tile>,<label>,<value>  lines; the whole set
goes out again whenever the GIGA reconnects. The same strings are kept under state "stats" so  deckctl state  and the web page show
exactly what the display shows.

"stats_sources:" adds JSON from other boards to the state before the tiles are built: roadwatch on the Pi 5 under road.*, the radar
detector bridge under radar.* when it exists. Any JSON object works; nested keys become dotted paths (road.counts.map).
The RADAR page of the display is fed from the same radar.* values by radar.py (Y lines), pushed here next to the tiles.

Two receivers are cross-referenced under xref.*: the UNO Q's u-blox (gps.*, from the worker) and whatever GPS hangs off the GIGA's
own RX pin (gps_giga.*, the Road Scout board): distance between the two fixes, which one has a fix, satellites of each.
"""
import json, math, threading, time, urllib.error, urllib.request
from radar import RadarModel

PAGES, TILES = 4, 8
LABEL_MAX, VALUE_MAX, TITLE_MAX = 15, 23, 15


def flatten(obj, prefix, out=None):
    """{"counts": {"map": 1}} under "road" -> {"road.counts.map": 1}"""
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items(): flatten(v, "%s.%s" % (prefix, k), out)
    elif isinstance(obj, list): out[prefix] = ", ".join(str(x) for x in obj[:6])
    else: out[prefix] = obj
    return out


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0; p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def xref(g1, g2):
    """compare two GPS state dicts -> xref.* values"""
    f1, f2 = int(g1.get("fix") or 0) > 0, int(g2.get("fix") or 0) > 0
    out = {"fix_q": f1, "fix_giga": f2, "sats": "%s / %s" % (g1.get("sats", "-"), g2.get("sats", "-")),
           "distance_m": None, "agree": "no fix", "best": "none"}
    if f1 and f2 and None not in (g1.get("lat"), g1.get("lon"), g2.get("lat"), g2.get("lon")):
        d = haversine_m(float(g1["lat"]), float(g1["lon"]), float(g2["lat"]), float(g2["lon"]))
        out["distance_m"] = round(d, 1)
        out["agree"] = "good" if d < 10 else "fair" if d < 30 else "poor"
        out["best"] = "both"
    elif f1: out["best"] = "UNO Q"; out["agree"] = "one fix"
    elif f2: out["best"] = "GIGA"; out["agree"] = "one fix"
    return out


def clean(text, n):
    return str(text).replace(",", " ").replace("\n", " ").replace("\r", "").strip()[:n]


def render_tile(t, get):
    """one tile config + a state getter -> (label, value) strings; the value carries a colour prefix (! bad, ~ warn, ^ good)"""
    label = clean(t.get("label", ""), LABEL_MAX)
    v = get(str(t.get("source", ""))) if t.get("source") else None
    e = get(str(t["extra"])) if t.get("extra") else None
    kind = t.get("kind", "num")
    colour = ""
    try:
        if kind == "fix":
            n = -1 if v is None else int(v)
            text = {-1: "none", 0: "no fix", 1: "fix", 2: "DGPS", 3: "PPS", 4: "RTK", 5: "float"}.get(n, "fix %d" % n)
            colour = "!" if n <= 0 else "^"
        elif kind == "bool":
            on = bool(v); text = t.get("true_text", "yes") if on else t.get("false_text", "no")     # not "on"/"off": YAML reads those as booleans
            colour = ("^" if on else "") if t.get("good_when", True) else ("!" if on else "^")
        elif kind == "age":
            text = "--" if not v else "%ds" % int(time.time() - float(v))
        elif kind == "text":
            text = "--" if v in (None, "") else str(v)
            if t.get("bad_if_set") and v not in (None, "", 0, False): colour = "!"
        else:
            if v is None: text = "--"
            else:
                fmt = t.get("fmt", "{}")
                text = fmt.format(v, e if e is not None else "-") if "{" in fmt else str(v)
                try:
                    x = float(v)
                    if "bad_below" in t and x < float(t["bad_below"]): colour = "!"
                    elif "bad_above" in t and x > float(t["bad_above"]): colour = "!"
                    elif "warn_below" in t and x < float(t["warn_below"]): colour = "~"
                    elif "warn_above" in t and x > float(t["warn_above"]): colour = "~"
                    elif "good_above" in t and x > float(t["good_above"]): colour = "^"
                    elif "good_below" in t and x < float(t["good_below"]): colour = "^"
                except (TypeError, ValueError): pass
    except (TypeError, ValueError) as ex:
        text = "?"; colour = "!"
    if v is not None and text not in ("--", "?"): text += str(t.get("unit", ""))
    return label, clean(colour + text, VALUE_MAX)


def build(pages_cfg, get):
    """-> {(page, "T"): title, (page, tile): (label, value)} for every configured page and tile"""
    out = {}
    for p, page in enumerate(pages_cfg[:PAGES]):
        out[(p, "T")] = clean(page.get("title", "PAGE %d" % (p + 1)), TITLE_MAX)
        for i, t in enumerate(page.get("tiles", [])[:TILES]): out[(p, i)] = render_tile(t, get)
    return out


def lines(full, previous=None):
    """the X lines to send: everything when previous is None, otherwise only what changed"""
    out = []
    for key, val in full.items():
        if previous is not None and previous.get(key) == val: continue
        if key[1] == "T": out.append("X,%d,T,%s" % (key[0], val))
        else: out.append("X,%d,%d,%s,%s" % (key[0], key[1], val[0], val[1]))
    return out


class StatsFeed(threading.Thread):
    def __init__(self, cfg, state, giga):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state; self.giga = giga
        self.sent = None; self._due = {}; self.giga.stats_sent = False
        self.radar = RadarModel(cfg, state); self.radar_sent = None       # the RADAR page: Y lines, same resend rule as the tiles
        self.radar_view = self.radar.view()

    def radar_bases(self):
        """where the radar bridge may be, best first: the address that worked last, the one its beacon came from (the boards
        share a network even when the Tailscale name does not resolve), then the configured URL's base, then DeckNet's Pi"""
        cfg_url = str(((self.cfg.get("stats_sources") or {}).get("radar") or {}).get("url") or "")
        cfg_base = cfg_url[:-len("/status")] if cfg_url.endswith("/status") else cfg_url.rstrip("/")
        fresh = time.time() - float(self.state.get("radar.beacon_at") or 0) < 30
        out = []
        for b in (self.state.get("radar.base"), "http://127.0.0.1:8097", self.state.get("radar.beacon") if fresh else None, cfg_base, "http://10.42.0.1:8097"):   # 127.0.0.1:8097 = the Pi's bridge over the USB cable (adb reverse), no network needed
            if b and b not in out: out.append(b)
        return out

    def pull_sources(self):
        now = time.time()
        for name, src in (self.cfg.get("stats_sources") or {}).items():
            url = str(src.get("url") or "")
            if not url or now < self._due.get(name, 0): continue
            self._due[name] = now + float(src.get("every", 2))
            urls = [b + "/status" for b in self.radar_bases()] if name == "radar" else [url]
            err = ""
            for u in urls:
                try:
                    req = urllib.request.Request(u, headers={"X-Deck-Token": str(src.get("token") or "")} if src.get("token") else {})
                    with urllib.request.urlopen(req, timeout=float(src.get("timeout", 3))) as r: d = json.load(r)
                    for k, v in flatten(d, name).items(): self.state.set(k, v)
                    self.state.set(name + ".ok", True); self.state.set(name + ".at", now); self.state.set(name + ".error", "")
                    if name == "radar": self.state.set("radar.base", u[:-len("/status")]); self.state.set("radar.detector_silent", False)
                    err = ""; break
                except urllib.error.HTTPError as ex:                        # the bridge answered (503 = the detector is silent): keep its address
                    err = "bridge: %s" % ex.code
                    if name == "radar": self.state.set("radar.base", u[:-len("/status")]); self.state.set("radar.detector_silent", ex.code == 503)
                    break
                except Exception as ex: err = str(ex)[:60]
            if err: self.state.set(name + ".ok", False); self.state.set(name + ".error", err)

    def cross_reference(self):
        self.state.update("xref", xref(self.state.get("gps", {}) or {}, self.state.get("gps_giga", {}) or {}))

    def push(self):
        full = build(self.cfg.get("stats") or [], self.state.get)
        self.state.set("stats.pages", [{"title": full.get((p, "T"), ""), "tiles": [list(full[(p, i)]) for i in range(TILES) if (p, i) in full]}
                                       for p in range(PAGES) if (p, "T") in full])
        if not self.state.get("links.giga"): self.sent = None; return
        if not getattr(self.giga, "stats_sent", False): self.sent = None
        out = lines(full, self.sent)
        rl, rd = self.radar.lines(self.radar_view, None if self.sent is None else self.radar_sent); out += rl
        for l in out: self.giga.send(l)
        self.sent = full; self.radar_sent = rd; self.giga.stats_sent = True
        if out: self.state.set("stats.sent_at", time.time())

    def run(self):
        while True:
            t0 = time.time()
            try: self.pull_sources(); self.cross_reference(); self.radar_view = self.radar.tick(); self.push()
            except Exception as ex: self.state.set("stats.error", str(ex)[:80])
            time.sleep(max(0.2, float((self.cfg.get("stats_rate") or {}).get("period", 1.0)) - (time.time() - t0)))

    def tile_action(self, page, tile):
        """the action attached to a tile in config.yaml, if any"""
        try: return str((self.cfg.get("stats") or [])[int(page)]["tiles"][int(tile)].get("action") or "")
        except (ValueError, IndexError, KeyError, TypeError): return ""
