#!/usr/bin/env python3
"""Adds the HM01 GPS node to the Pi's cyberdeck service (deckhub ~/cyberdeck): cyberdeck.py + front.html.

  python3 apply_hm01.py <cyberdeck dir>          patch in place (each file keeps a .bak-hm01 copy)
  python3 apply_hm01.py <cyberdeck dir> --check  only report whether every anchor is found once

Why a patch script and not a copy: cyberdeck.py and front.html are edited live on the Pi, ahead of git, so the change
is applied to whatever is there. Every edit is anchored on text that must appear exactly once; if any anchor is
missing or repeated nothing is written. Running it twice is a no-op (the marker "HM01 GPS node" is checked first).

What it adds:
  - class Hm01Gps: UDP 47804. Answers DECKGPS? with DECKGPS! (the node's discovery), takes DECKGPS,<deck token>,{json}
    (token = the deck token cyberdeck already loads), writes gps_hm01 + links.hm01, logs ~/gps_log/hm01_YYYYMMDD.csv.
  - sync_active_gps: hm01 is a supporting receiver after the tracker (and before the phone), and GPS_PREFER lets the
    dashboard make any receiver the one placing the deck while it has a usable fix (>= 3 sats, HDOP <= 6.5).
  - POST /gps/prefer {source: auto|giga|pi-hat|tracker|hm01} (trusted peers, like /phone/sensors), kept in
    ~/.config/cyberdeck/gps_prefer.json. GET /gps gains receivers.hm01, prefer, hm01_offset_m (metres to each receiver).
  - front.html: SETTINGS / NAV gets a "GPS Receiver" row: AUTO | HM01 PRIMARY and a live HM01-vs-others line.
"""
import os, shutil, sys

MARK = "HM01 GPS node"

PY = [
    # 1. the dashboard's choice, loaded at start
    ('_LAST_ACTIVE_FIX = {"g": None, "t": 0.0, "saved_t": 0.0}\n',
     '_LAST_ACTIVE_FIX = {"g": None, "t": 0.0, "saved_t": 0.0}\n'
     'GPS_PREFER_PATH = os.path.expanduser("~/.config/cyberdeck/gps_prefer.json")   # HM01 GPS node: the dashboard\'s receiver choice (POST /gps/prefer)\n'
     'GPS_PREFER = "auto"   # auto = the normal chain in _sync_active_gps_impl; giga | pi-hat | tracker | hm01 = that receiver places the deck while it has a usable fix\n'
     'GPS_SOURCES = ("auto", "giga", "pi-hat", "tracker", "hm01")\n'
     'def _load_gps_prefer():\n'
     '    try: v = str(json.load(open(GPS_PREFER_PATH)).get("source") or "auto")\n'
     '    except (OSError, ValueError, AttributeError): v = "auto"\n'
     '    return v if v in GPS_SOURCES else "auto"\n'),

    # 2. selection: read hm01, its freshness, its place in the map
    ('    phone = state.get("gps_phone") or {}\n\n    def fresh_fix(',
     '    phone = state.get("gps_phone") or {}\n    hm01 = state.get("gps_hm01") or {}   # HM01 GPS node (Hm01Gps, UDP 47804)\n\n    def fresh_fix('),
    ('    phone_ok = PHONE_GPS and fresh_fix(phone, 18.0, 25.0)   # gps.phone: false -> never a fallback\n',
     '    phone_ok = PHONE_GPS and fresh_fix(phone, 18.0, 25.0)   # gps.phone: false -> never a fallback\n'
     '    hm01_ok = fresh_fix(hm01, 5.0, 8.0)                      # 5 Hz over WiFi: a short window\n'),
    ('        "tracker": (trk_ok, tracker, "secondary", 1),\n    }\n',
     '        "tracker": (trk_ok, tracker, "secondary", 1),\n        "hm01": (hm01_ok, hm01, "supporting", 0),\n    }\n'),

    # 3. the dashboard's pick wins while it has a usable fix; otherwise the sticky chain as before
    ('    chosen = None\n    if locked_src in hw_map:\n',
     '    chosen = None\n'
     '    if GPS_PREFER in hw_map:   # picked on the dashboard (POST /gps/prefer): it places the deck while its fix is usable, else the chain below\n'
     '        p_ok, p_d, p_role, p_prio = hw_map[GPS_PREFER]\n'
     '        if p_ok and _safe_int(p_d.get("sats"), 0) >= 3 and _safe_float(p_d.get("hdop"), 1.5) <= 6.5:\n'
     '            chosen = dict(p_d, source=GPS_PREFER, role="primary (selected)")\n'
     '    if chosen is None and locked_src in hw_map:\n'),

    # 4. supporting: after the tracker, before the phone
    ('        elif trk_ok:\n            chosen = dict(tracker, source="tracker", role="secondary")\n',
     '        elif trk_ok:\n            chosen = dict(tracker, source="tracker", role="secondary")\n'
     '        elif hm01_ok:\n            chosen = dict(hm01, source="hm01", role="supporting")\n'),

    # 5. no fix anywhere: hm01 can still be the best "searching" receiver
    ('            if alive(tracker, "links.tracker", 15.0):\n'
     '                candidates.append((_safe_int(tracker.get("sats"), 0), _safe_int(tracker.get("visible"), 0), 1, dict(tracker, source="tracker", role="secondary")))\n',
     '            if alive(tracker, "links.tracker", 15.0):\n'
     '                candidates.append((_safe_int(tracker.get("sats"), 0), _safe_int(tracker.get("visible"), 0), 1, dict(tracker, source="tracker", role="secondary")))\n'
     '            if alive(hm01, "links.hm01", 10.0):\n'
     '                candidates.append((_safe_int(hm01.get("sats"), 0), _safe_int(hm01.get("visible"), 0), 0, dict(hm01, source="hm01", role="supporting")))\n'),
    ('for x in (giga, pi_hat, tracker) if isinstance(x, dict)]\n            cnos',
     'for x in (giga, pi_hat, tracker, hm01) if isinstance(x, dict)]\n            cnos'),
    ('for x in (giga, pi_hat, tracker) if isinstance(x, dict) and x.get("best_cno")]',
     'for x in (giga, pi_hat, tracker, hm01) if isinstance(x, dict) and x.get("best_cno")]'),

    # 6. latest.json snapshot
    ('                    "tracker": state.get("gps_tracker") or {},\n                }\n',
     '                    "tracker": state.get("gps_tracker") or {},\n                    "hm01": state.get("gps_hm01") or {},\n                }\n'),

    # 7. the receiver thread
    ('class Giga(threading.Thread):\n',
     'class Hm01Gps(threading.Thread):\n'
     '    """HM01 GPS node (AI-Cyberdeck hm01_node/: UNO R4 WiFi + a salvaged drone board\'s u-blox MAX-6Q) on UDP 47804.\n'
     '    The node broadcasts DECKGPS? and gets DECKGPS! back, so it finds this Pi on any network they share; then it sends\n'
     '    DECKGPS,<deck token>,{json} at 5 Hz. Lands in gps_hm01 + links.hm01: a supporting receiver in sync_active_gps, or the\n'
     '    one placing the deck when the dashboard picks it (POST /gps/prefer {source: hm01}). Logs ~/gps_log/hm01_YYYYMMDD.csv."""\n'
     '    PORT = 47804\n'
     '    def __init__(self, state, token):\n'
     '        super().__init__(daemon=True); self.state = state; self.token = (token or "").encode(); self.packets = 0; self.rejected = 0; self.last = 0.0\n'
     '\n'
     '    def handle(self, data, ip, now):\n'
     '        """one datagram -> the reply to send back (or None)"""\n'
     '        import hmac\n'
     '        if data.startswith(b"DECKGPS?"): return b"DECKGPS!,cyberdeck"\n'
     '        if not data.startswith(b"DECKGPS,"): return None\n'
     '        tok, _, js = data[8:].partition(b",")\n'
     '        if not self.token or not hmac.compare_digest(tok, self.token):\n'
     '            self.rejected += 1; self.state.set("hm01.rejected", self.rejected); return None\n'
     '        try: d = json.loads(js.decode("utf-8", "replace"))\n'
     '        except ValueError: d = None\n'
     '        if not isinstance(d, dict): self.rejected += 1; self.state.set("hm01.rejected", self.rejected); return None\n'
     '        fix = _safe_int(d.get("fix"), 0); kn = _safe_float(d.get("knots"), 0.0) or 0.0\n'
     '        g = {"fix": fix, "sats": _safe_int(d.get("sats"), 0), "visible": _safe_int(d.get("inview"), 0), "hdop": _safe_float(d.get("hdop")),\n'
     '             "knots": round(kn, 2), "mph": round(kn * 1.15078, 2), "kmh": round(kn * 1.852, 2), "course": _safe_float(d.get("course")),\n'
     '             "utc": str(d.get("utc") or "")[:12], "date": str(d.get("date") or "")[:8], "fixes_per_s": _safe_float(d.get("hz")),\n'
     '             "rssi": _safe_int(d.get("rssi"), 0), "node": ip, "fw": str(d.get("fw") or "")[:12], "rx": now, "t": now, "source": "hm01", "role": "supporting"}\n'
     '        if fix > 0: g.update(lat=_safe_float(d.get("lat")), lon=_safe_float(d.get("lon")), alt=_safe_float(d.get("alt")))\n'
     '        else: g.update(lat=None, lon=None, alt=None)\n'
     '        self.packets += 1; self.last = now\n'
     '        self.state.update("gps_hm01", g); self.state.set("links.hm01", True); self.state.set("hm01.packets", self.packets)\n'
     '        sync_active_gps(self.state)\n'
     '        log_gps_sample("hm01", g, self.state)\n'
     '        return None\n'
     '\n'
     '    def run(self):\n'
     '        import socket as _s\n'
     '        while True:\n'
     '            try:\n'
     '                srv = _s.socket(_s.AF_INET, _s.SOCK_DGRAM); srv.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1)\n'
     '                srv.bind(("0.0.0.0", self.PORT)); srv.settimeout(2.0); self.state.set("links.hm01", False)\n'
     '                while True:\n'
     '                    try: data, addr = srv.recvfrom(1500)\n'
     '                    except _s.timeout: data = None\n'
     '                    now = time.time()\n'
     '                    if data:\n'
     '                        try:\n'
     '                            r = self.handle(data, addr[0], now)\n'
     '                            if r: srv.sendto(r, addr)\n'
     '                        except Exception as e: self.state.set("hm01.error", str(e)[:100])   # one bad datagram must not end the thread\n'
     '                    if self.last and now - self.last > 10.0 and self.state.get("links.hm01"): self.state.set("links.hm01", False)\n'
     '            except OSError as e:\n'
     '                self.state.set("links.hm01", False); self.state.set("hm01.error", str(e)[:100]); time.sleep(5)\n'
     '\n'
     '\n'
     'class Giga(threading.Thread):\n'),

    # 8. Deck: load the choice, create and start the thread
    ('        global PHONE_GPS; PHONE_GPS = bool((self.cfg.get("gps") or {}).get("phone", True))   # see PHONE_GPS at the top\n',
     '        global PHONE_GPS; PHONE_GPS = bool((self.cfg.get("gps") or {}).get("phone", True))   # see PHONE_GPS at the top\n'
     '        global GPS_PREFER; GPS_PREFER = _load_gps_prefer()                                     # HM01 GPS node: the dashboard\'s receiver choice\n'
     '        print("gps: receiver choice %s" % GPS_PREFER, flush=True)\n'),
    ('        self.token = self.load_token()\n',
     '        self.token = self.load_token()\n'
     '        self.hm01 = Hm01Gps(self.state, self.token)                       # HM01 GPS node on UDP 47804 (same deck token)\n'),
    ('self.pigps.start(); self.tracker.start();',
     'self.pigps.start(); self.tracker.start(); self.hm01.start();'),

    # 9. POST /gps/prefer and the report
    ('    def gps_report(self):\n',
     '    def gps_prefer(self, source):\n'
     '        """POST /gps/prefer (HM01 GPS node): which receiver places the deck. auto = the normal chain; a receiver = it wins\n'
     '        whenever its fix is usable (>= 3 sats, HDOP <= 6.5) and the chain takes over when it is not."""\n'
     '        global GPS_PREFER\n'
     '        source = (source or "").strip().lower().replace("_", "-")\n'
     '        if source not in GPS_SOURCES: return {"ok": False, "error": "source: " + " | ".join(GPS_SOURCES), "prefer": GPS_PREFER}\n'
     '        GPS_PREFER = source\n'
     '        try:\n'
     '            os.makedirs(os.path.dirname(GPS_PREFER_PATH), exist_ok=True)\n'
     '            with open(GPS_PREFER_PATH, "w") as f: json.dump({"source": source, "t": time.time()}, f)\n'
     '        except OSError: pass\n'
     '        with _ACTIVE_FIX_LOCK:   # drop the sticky lock so the new choice (or the chain) takes over now; the speed EMA treats it as a handover\n'
     '            _LAST_ACTIVE_FIX.pop("src", None); _LAST_ACTIVE_FIX["switch_t"] = time.time()\n'
     '        sync_active_gps(self.state)\n'
     '        self.toast("GPS: " + ("automatic receiver choice" if source == "auto" else source.upper() + " is primary"))\n'
     '        return {"ok": True, "prefer": source, "active_source": (self.state.get("gps") or {}).get("source")}\n'
     '\n'
     '    def gps_report(self):\n'),
    ('            "phone": one(s.get("gps_phone"), "phone", "fallback"),\n        }\n',
     '            "phone": one(s.get("gps_phone"), "phone", "fallback"),\n'
     '            "hm01": one(s.get("gps_hm01"), "hm01", "primary (selected)" if GPS_PREFER == "hm01" else "supporting"),\n'
     '        }\n'
     '        def dist_m(a, b):   # HM01 accuracy tests: metres between two receivers that both have a fix\n'
     '            try:\n'
     '                if int(a.get("fix") or 0) <= 0 or int(b.get("fix") or 0) <= 0 or a.get("lat") is None or b.get("lat") is None: return None\n'
     '                la1, lo1, la2, lo2 = map(math.radians, (float(a["lat"]), float(a["lon"]), float(b["lat"]), float(b["lon"])))\n'
     '                h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2\n'
     '                return round(2 * 6371000 * math.asin(min(1.0, math.sqrt(h))), 1)\n'
     '            except (TypeError, ValueError, AttributeError): return None\n'
     '        hm = s.get("gps_hm01") or {}\n'
     '        hm_off = {k: dist_m(hm, v) for k, v in (("giga", giga_g), ("pi_hat", pi_g), ("tracker", tracker_g), ("phone", s.get("gps_phone") or {}))}\n'),
    ('"position": p, "receivers": {k: v for k, v in rec.items() if v},',
     '"position": p, "receivers": {k: v for k, v in rec.items() if v}, "prefer": GPS_PREFER, "hm01_offset_m": {k: v for k, v in hm_off.items() if v is not None},'),
    ('                if self.path.startswith("/screen"):\n                    r = screen.update(body)\n',
     '                if self.path.startswith("/gps/prefer"):                          # HM01 GPS node: {source: auto|giga|pi-hat|tracker|hm01} from the dashboard\n'
     '                    if not self._trusted_peer(): return self._json(401, {"error": "X-Deck-Token required"})\n'
     '                    return self._json(200, deck.gps_prefer(str(body.get("source") or "")))\n'
     '                if self.path.startswith("/screen"):\n                    r = screen.update(body)\n'),
]

HTML = [
    ('<table class="nav-settings-table" id="screenset">\n      <tbody>\n',
     '<table class="nav-settings-table" id="screenset">\n      <tbody>\n'
     '        <!-- HM01 GPS node: which receiver places the deck (POST /gps/prefer) + a live comparison for accuracy tests -->\n'
     '        <tr>\n'
     '          <td class="nst-cat">\n'
     '            GPS Receiver\n'
     '            <small>AUTO keeps the normal chain (GIGA, Pi HAT, Tracker, then HM01). HM01 PRIMARY lets the UNO R4 node place the deck while it has a fix.</small>\n'
     '          </td>\n'
     '          <td class="nst-ctrl">\n'
     '            <div class="btns" style="height:34px">\n'
     '              <div class="btn" id="gpsp-auto" onclick="setGpsPrefer(\'auto\')">AUTO</div>\n'
     '              <div class="btn" id="gpsp-hm01" onclick="setGpsPrefer(\'hm01\')">HM01 PRIMARY</div>\n'
     '            </div>\n'
     '            <div id="gpsp-info" style="font-size:12px;line-height:1.5;color:var(--dim);margin-top:6px">&hellip;</div>\n'
     '          </td>\n'
     '        </tr>\n'),
    ('window._cdOnTabSwitch = function(name) {\n',
     '// HM01 GPS node: SETTINGS / NAV > GPS Receiver\n'
     'window.setGpsPrefer = async function(source) {\n'
     '  try {\n'
     '    const r = await (await fetch(\'/gps/prefer\', {method: \'POST\', headers: {\'Content-Type\': \'application/json\'}, body: JSON.stringify({source})})).json();\n'
     '    showToast(r.ok ? (source === \'auto\' ? \'GPS: automatic\' : \'GPS: \' + source.toUpperCase() + \' primary\') : (r.error || \'GPS choice refused\'), !r.ok);\n'
     '  } catch (e) { showToast(\'GPS choice error\', true); }\n'
     '  window.pollGpsPrefer();\n'
     '};\n'
     'window.pollGpsPrefer = async function() {\n'
     '  const box = document.getElementById(\'gpsp-info\'); if (!box) return;\n'
     '  try {\n'
     '    const r = await (await fetch(\'/gps\', {cache: \'no-store\'})).json(), h = (r.receivers || {}).hm01, off = r.hm01_offset_m || {};\n'
     '    [\'auto\', \'hm01\'].forEach(k => { const b = document.getElementById(\'gpsp-\' + k); if (b) b.classList.toggle(\'on\', (r.prefer || \'auto\') === k); });\n'
     '    const names = {giga: \'GIGA\', pi_hat: \'Pi HAT\', tracker: \'Tracker\', phone: \'Phone\'}, num = v => (typeof v === \'number\' ? v : \'-\');\n'
     '    let t = \'Placing the deck: \' + String(r.active_source || \'-\').toUpperCase() + \' \\u00b7 \';\n'
     '    t += h ? (\'HM01: \' + (h.fix > 0 ? \'fix\' : \'no fix\') + \', \' + num(h.sats) + \' sats, HDOP \' + num(h.hdop) + \', \' + num(h.fixes_per_s) + \' Hz, \' + num(h.age_s) + \' s ago\') : \'HM01: not heard yet\';\n'
     '    const o = Object.keys(off).map(k => (names[k] || k) + \' \' + num(off[k]) + \' m\');\n'
     '    box.textContent = t + (o.length ? \'  |  HM01 is this far from: \' + o.join(\', \') : \'\');\n'
     '  } catch (e) { box.textContent = \'GPS status unavailable\'; }\n'
     '};\n'
     'setInterval(() => { const p = document.getElementById(\'mapset\'); if (p && p.classList.contains(\'on\')) window.pollGpsPrefer(); }, 2000);\n'
     '\n'
     'window._cdOnTabSwitch = function(name) {\n'),
]


def patch(path, edits, check):
    src = open(path, encoding="utf-8").read()
    if MARK in src: print("%s: already has the HM01 changes" % os.path.basename(path)); return True
    bad = [(i + 1, src.count(a)) for i, (a, _) in enumerate(edits) if src.count(a) != 1]
    if bad:
        for n, c in bad: print("%s: edit %d anchor found %d times (needs exactly 1)" % (os.path.basename(path), n, c))
        return False
    if check: print("%s: all %d anchors found once" % (os.path.basename(path), len(edits))); return True
    for a, b in edits: src = src.replace(a, b, 1)
    shutil.copy2(path, path + ".bak-hm01")
    open(path, "w", encoding="utf-8", newline="\n").write(src)
    print("%s: patched (%d edits, original kept as %s.bak-hm01)" % (os.path.basename(path), len(edits), os.path.basename(path)))
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    d, check = sys.argv[1], "--check" in sys.argv
    files = ((os.path.join(d, "cyberdeck.py"), PY), (os.path.join(d, "front.html"), HTML))
    # check both first, so a failure in one never leaves the other patched alone
    if not all(patch(p, e, True) for p, e in files): sys.exit(1)
    if not check and not all(patch(p, e, False) for p, e in files): sys.exit(1)
