"""STUDIO tab: ScrapWired on the deck (owner 2026-10-21: "add the AI director to the cyberdeck application to drop files to the
Pi 5 for review and edit for YouTube").

ScrapWired already runs on this Pi: the hub (~/scrapwired/hub.py, :8099 - the shared episode, the script-writing AI director, take
storage under /srv/recordings/scrapwired/<episode>/, compaction, assemble) and the editor (~/scrapwired/editor/editor.py, :8098,
proxied by the hub at /editor/ - the AI editor + Director: analysis, edit plans, previews, finals). This module is the deck's side:

  takes from the deck   REC MAP    the globe's canvas (deck/follow.js records it with MediaRecorder, webm) -> a take
                        REC CAM    the Pi's ultrawide (pi_camera.py records H.264 while its snapshots keep going) -> a take
                        REC SCREEN the whole deck screen with wf-recorder when it is installed (sudo apt install wf-recorder)
                        every one lands in the hub's current episode through the hub's own upload API (POST /api/recording), so
                        the hub numbers it, writes the sidecars and lists it next to the studio's takes
  drop from elsewhere   POST /studio/drop?name=  (deck token off this Pi): a file from the phone / PC -> a take, or (.json) into
                        <episode>/director/ for the globe director's scene and run exports
  review                GET /studio: the episode, the takes (keep / star / note / trash through the hub), compaction + assemble
                        state, the recorder states, disk; the hub's and the editor's pages are framed in the tab for the full tools
"""
import http.client, json, os, shutil, subprocess, tempfile, threading, time, urllib.parse, urllib.request

CLIP_EXT = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi", ".mts")
CAM_CTL = "/dev/shm/pi-camera/record.json"
CAM_STATUS = "/dev/shm/pi-camera/record.status.json"
CAM_TMP = "/dev/shm/pi-camera"          # the clip is written to RAM while recording (a minute of 720p is ~30-60 MB), then uploaded


class Studio:
    def __init__(self, cfg, state, programs, nav=None):
        c = cfg.get("studio") or {}
        self.hub = str(c.get("hub") or "http://127.0.0.1:8099").rstrip("/")
        self.editor = str(c.get("editor") or "http://127.0.0.1:8098").rstrip("/")
        self.rec_dir = str(c.get("rec_dir") or "/srv/recordings/scrapwired")
        self.state, self.programs, self.nav = state, programs, nav
        self.lock = threading.Lock()
        self.map_rec = {"state": "idle"}        # idle | starting | recording | uploading | done | error
        self.cam_rec = {"state": "idle"}
        self.scr_rec = {"state": "idle"}; self._scr_proc = None; self._scr_path = None
        self._cmd = None; self._cmd_id = 0      # one pending command for the globe's follow script
        self.last_error = ""

    # ---- hub / editor
    def _hub(self, path, body=None, method=None, timeout=10, raw=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        h = {"Content-Type": "application/json"} if body is not None else {}
        h.update(headers or {})
        r = urllib.request.urlopen(urllib.request.Request(self.hub + path, data=data, method=method or ("POST" if data is not None else "GET"), headers=h), timeout=timeout)
        txt = r.read().decode(errors="replace")
        try: return json.loads(txt or "{}")
        except ValueError: return {"raw": txt[:200]}

    def hub_state(self):
        try: return self._hub("/api/state", timeout=5)
        except Exception as e: self.last_error = "hub: %s" % str(e)[:80]; return None

    def status(self):
        st = self.hub_state() or {}
        ep = st.get("episode") or ""
        takes, assemble = [], None
        if ep:
            try:
                t = self._hub("/api/takes?episode=" + urllib.parse.quote(ep), timeout=8)
                takes, assemble = t.get("takes") or [], t.get("assemble")
            except Exception as e: self.last_error = "takes: %s" % str(e)[:80]
        try: editor_ok = urllib.request.urlopen(self.editor + "/api/library", timeout=4).status == 200
        except Exception: editor_ok = False
        try: du = shutil.disk_usage(self.rec_dir); disk = {"free_gb": round(du.free / 1e9, 1), "pct": round(100 * du.used / du.total)}
        except OSError: disk = None
        with self.lock:
            if self.map_rec.get("state") == "starting" and time.time() - self.map_rec.get("started", 0) > 15:   # the globe never answered
                self.map_rec = {"state": "error", "detail": "the globe is not loaded: open the MAP tab once (it records itself), then REC MAP again"}
                self._cmd = None
            mr, cr, sr = dict(self.map_rec), dict(self.cam_rec), dict(self.scr_rec)
        for r in (mr, cr, sr):
            if r.get("started") and r.get("state") == "recording": r["elapsed_s"] = round(time.time() - r["started"])
        cam = (self.programs.snapshot() if self.programs else {}).get("camera") or {}
        return {"ok": bool(st), "hub": bool(st), "editor": editor_ok, "episode": ep, "topic": (st.get("topic") or "")[:160], "backend": st.get("backend"),
                "segments": len(st.get("segments") or []), "current": st.get("current"), "hub_cam": (st.get("cam") or {}).get("available"),
                "takes": [{k: t.get(k) for k in ("name", "take", "dur", "size", "keep", "star", "note", "playable", "trashed", "url", "recorded", "source", "compact")} for t in takes],
                "assemble": assemble, "map_rec": mr, "cam_rec": cr, "screen_rec": sr, "camera_program": cam.get("state"),
                "wf_recorder": bool(shutil.which("wf-recorder")), "disk": disk, "error": self.last_error,
                "hub_url": self.hub, "editor_url": self.hub + "/editor/"}

    def take(self, name, changes=None, action=None, episode=None):
        ep = episode or (self.hub_state() or {}).get("episode") or ""
        q = "/api/take?episode=%s&name=%s" % (urllib.parse.quote(ep), urllib.parse.quote(name))
        if action in ("trash", "restore"): return self._hub(q + "&action=" + action, raw=b"", timeout=20)
        return self._hub(q, body={k: v for k, v in (changes or {}).items() if k in ("keep", "star", "note")}, timeout=20)

    def assemble(self, trim=True):
        ep = (self.hub_state() or {}).get("episode") or ""
        return self._hub("/api/assemble", body={"episode": ep, "trim": bool(trim)}, timeout=20)

    # ---- uploads: a clip -> a take in the current episode (the hub names it and writes the sidecars)
    def upload_file(self, path, ext, dur=None, source="deck", label=""):
        ep = (self.hub_state() or {}).get("episode") or ""
        if not ep: raise RuntimeError("the hub has no current episode")
        q = {"episode": ep, "ext": ext.lstrip(".")}
        if dur: q["dur"] = "%.2f" % float(dur)
        size = os.path.getsize(path)
        u = urllib.parse.urlsplit(self.hub)
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=600)
        with open(path, "rb") as f:
            conn.request("POST", "/api/recording?" + urllib.parse.urlencode(q), body=f, headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"})
            r = conn.getresponse(); txt = r.read().decode(errors="replace")
        if r.status != 200: raise RuntimeError("hub %d: %s" % (r.status, txt[:120]))
        out = json.loads(txt)
        note = ("%s - from the deck%s" % (source, (": " + label) if label else ""))[:200]
        try: self.take(out.get("name", ""), {"note": note}, episode=ep)
        except Exception: pass
        out["episode"] = ep; return out

    def drop(self, name, body_path):
        """a file dropped from the phone / PC: clips become takes; .json (the globe director's exports) go to <episode>/director/"""
        name = os.path.basename(name or "drop.bin"); ext = os.path.splitext(name)[1].lower()
        if ext in CLIP_EXT: return self.upload_file(body_path, ext, source="drop", label=name)
        ep = (self.hub_state() or {}).get("episode") or "_inbox"
        d = os.path.join(self.rec_dir, ep, "director" if ext == ".json" else "drops"); os.makedirs(d, exist_ok=True)
        dest = os.path.join(d, time.strftime("%Y%m%d-%H%M%S_") + "".join(c for c in name if c.isalnum() or c in "._- ")[:80])
        shutil.move(body_path, dest); return {"saved": dest, "episode": ep}

    def broll_log(self, status, label="bimo-broll"):
        """BIMO's b-roll beat log (his panel's GET /broll: every beat's id, start and end as epoch seconds) -> <episode>/director/,
        so the editor can line the takes up with what he was doing"""
        beats = (status or {}).get("beats") or []
        if not beats: return {"saved": None, "note": "no beats to file"}
        row = {"kind": "bimo-broll", "channel": status.get("chan"), "scripted": status.get("scripted"), "started": status.get("started"),
               "stopped": status.get("stopped"), "beats": beats, "log": status.get("log") or []}
        fd, tmp = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f: json.dump(row, f, indent=1)
        return self.drop(label + ".json", tmp)

    # ---- REC MAP: a command for deck/follow.js (it polls /gev/clipcmd), the clip comes back through /studio/upload
    def map_record(self, action):
        with self.lock:
            if action == "start":
                if self.map_rec.get("state") in ("recording", "starting"): return {"ok": False, "error": "already recording the map"}
                self._cmd_id += 1; self._cmd = {"id": self._cmd_id, "action": "record_start"}
                self.map_rec = {"state": "starting", "started": time.time()}
            elif action == "stop":
                self._cmd_id += 1; self._cmd = {"id": self._cmd_id, "action": "record_stop"}
                if self.map_rec.get("state") == "recording": self.map_rec["state"] = "uploading"
            else: return {"ok": False, "error": "action: start|stop"}
        return {"ok": True, "map_rec": dict(self.map_rec)}

    def clipcmd_get(self):
        with self.lock: c = self._cmd; self._cmd = None
        return {"ok": True, "cmd": c}

    def clipcmd_report(self, body):
        with self.lock:
            st = str(body.get("status") or "")
            if st in ("recording", "uploading", "error", "idle"):
                self.map_rec.update({"state": st, "detail": str(body.get("detail") or "")[:160]})
                if st == "recording" and not self.map_rec.get("started"): self.map_rec["started"] = time.time()
        return {"ok": True}

    def map_uploaded(self, out):
        with self.lock: self.map_rec = {"state": "done", "take": out.get("name"), "episode": out.get("episode"), "t": time.time()}

    # ---- REC CAM: the ultrawide through pi_camera.py's control file (the camera program must be running)
    def cam_record(self, action):
        if action == "start":
            if self.programs: self.programs.start("camera")
            os.makedirs(CAM_TMP, exist_ok=True)
            path = os.path.join(CAM_TMP, time.strftime("deck-cam_%Y%m%d-%H%M%S.mp4"))
            self._ctl({"action": "start", "path": path, "t": time.time()})
            with self.lock: self.cam_rec = {"state": "starting", "started": time.time(), "path": path}
            threading.Thread(target=self._cam_watch, daemon=True).start()
            return {"ok": True, "cam_rec": dict(self.cam_rec)}
        if action == "stop":
            self._ctl({"action": "stop", "t": time.time()})
            with self.lock:
                if self.cam_rec.get("state") in ("recording", "starting"): self.cam_rec["state"] = "stopping"
            return {"ok": True, "cam_rec": dict(self.cam_rec)}
        return {"ok": False, "error": "action: start|stop"}

    def _ctl(self, d):
        tmp = CAM_CTL + ".tmp"
        with open(tmp, "w") as f: json.dump(d, f)
        os.replace(tmp, CAM_CTL)

    def _cam_watch(self):
        """follows pi_camera.py's status file: recording -> (stop) -> file closed -> upload it as a take"""
        t0 = time.time(); path = self.cam_rec.get("path")
        while time.time() - t0 < 3600:
            time.sleep(1)
            try: st = json.load(open(CAM_STATUS))
            except (OSError, ValueError): st = {}
            if st.get("path") != path:
                if time.time() - t0 > 20 and self.cam_rec.get("state") == "starting":
                    with self.lock: self.cam_rec = {"state": "error", "detail": "the camera did not start recording (is the camera program running?)"}
                    return
                continue
            s = st.get("state")
            prog = ((self.programs.snapshot() if self.programs else {}).get("camera") or {}).get("state")
            if s == "recording" and prog not in ("active", "starting"):                       # the camera program died mid-take
                with self.lock: self.cam_rec = {"state": "error", "detail": "the camera program stopped while recording (see ~/cyberdeck/logs/camera.log)"}
                return
            if s == "recording":
                with self.lock:
                    if self.cam_rec.get("state") == "starting": self.cam_rec["state"] = "recording"; self.cam_rec["started"] = st.get("started") or time.time()
            elif s == "error":
                with self.lock: self.cam_rec = {"state": "error", "detail": str(st.get("error") or "")[:160]}
                return
            elif s == "done":
                with self.lock: self.cam_rec["state"] = "uploading"
                try:
                    out = self.upload_file(path, ".mp4", dur=st.get("dur"), source="ultrawide")
                    with self.lock: self.cam_rec = {"state": "done", "take": out.get("name"), "episode": out.get("episode"), "t": time.time()}
                except Exception as e:
                    with self.lock: self.cam_rec = {"state": "error", "detail": "upload: %s" % str(e)[:120]}
                finally:
                    try: os.remove(path)
                    except OSError: pass
                return

    # ---- REC SCREEN: wf-recorder (Wayland), optional
    def screen_record(self, action):
        wf = shutil.which("wf-recorder")
        if action == "start":
            if not wf: return {"ok": False, "error": "wf-recorder is not installed: sudo apt install wf-recorder"}
            if self._scr_proc and self._scr_proc.poll() is None: return {"ok": False, "error": "already recording the screen"}
            os.makedirs(CAM_TMP, exist_ok=True)
            self._scr_path = os.path.join(CAM_TMP, time.strftime("deck-screen_%Y%m%d-%H%M%S.mp4"))
            env = dict(os.environ, XDG_RUNTIME_DIR=os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid(), WAYLAND_DISPLAY=os.environ.get("WAYLAND_DISPLAY") or "wayland-0")
            self._scr_proc = subprocess.Popen([wf, "-f", self._scr_path, "-c", "libx264", "-p", "preset=ultrafast", "-p", "crf=23", "-r", "30"],
                                              env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with self.lock: self.scr_rec = {"state": "recording", "started": time.time(), "path": self._scr_path}
            return {"ok": True, "screen_rec": dict(self.scr_rec)}
        if action == "stop":
            p = self._scr_proc
            if not p or p.poll() is not None: return {"ok": False, "error": "not recording the screen"}
            with self.lock: self.scr_rec["state"] = "uploading"
            def fin():
                try: p.send_signal(2); p.wait(timeout=30)
                except Exception: p.kill()
                try:
                    dur = time.time() - self.scr_rec.get("started", time.time())
                    out = self.upload_file(self._scr_path, ".mp4", dur=dur, source="screen")
                    with self.lock: self.scr_rec = {"state": "done", "take": out.get("name"), "episode": out.get("episode"), "t": time.time()}
                except Exception as e:
                    with self.lock: self.scr_rec = {"state": "error", "detail": str(e)[:120]}
                finally:
                    try: os.remove(self._scr_path)
                    except OSError: pass
            threading.Thread(target=fin, daemon=True).start()
            return {"ok": True, "screen_rec": dict(self.scr_rec)}
        return {"ok": False, "error": "action: start|stop"}


def receive_body(handler, limit=4 << 30):
    """stream a POST body to a temp file (clips can be hundreds of MB; never hold one in RAM) -> path"""
    n = int(handler.headers.get("Content-Length") or 0)
    if n <= 0 or n > limit: raise ValueError("Content-Length required (max %d bytes)" % limit)
    fd, path = tempfile.mkstemp(prefix="deck-drop-", dir=CAM_TMP if os.path.isdir(CAM_TMP) and n < (400 << 20) else None)
    with os.fdopen(fd, "wb") as f:
        left = n
        while left > 0:
            chunk = handler.rfile.read(min(1 << 20, left))
            if not chunk: break
            f.write(chunk); left -= len(chunk)
    return path
