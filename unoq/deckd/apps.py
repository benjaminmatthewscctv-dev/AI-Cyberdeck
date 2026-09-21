"""App store + launcher. Apps are uploaded through the web dashboard (or the API), kept in ~/deck-apps/<id>/ with a manifest, and
launched from the dashboard or from the APPS page on the GIGA. Launching means, per target:
  linux   run the uploaded script / program on the UNO Q (output captured, can be stopped)
  esp32   flash the .bin with esptool (merged image at 0x0, or an app image at 0x10000) to the ESP32 on apps.esp32_port
  giga    flash the sketch .bin into the GIGA over WiFi          gauge   flash firmware.bin into the display
  mcu     build + flash a sketch archive (.tar.gz) into the UNO Q's microcontroller
Every firmware target also gets a "stock" entry: the last deck firmware that went through OTA, so the way back is one tap."""
import os, re, json, time, shutil, threading, subprocess, sys
from core import expand

ROOT = os.path.expanduser("~/deck-apps")
TARGETS = ("linux", "esp32", "av", "giga", "gauge", "mcu")
ESP_VIDS = (0x303A, 0x10C4, 0x1A86, 0x0403)                        # Espressif native USB, CP210x, CH34x, FTDI


class Apps:
    def __init__(self, cfg, state, ota, giga, av=None):
        self.av = av; self.cfg = cfg; self.state = state; self.ota = ota; self.giga = giga
        self.proc = None; self.running = None; self.log = []; self.lock = threading.Lock()
        os.makedirs(ROOT, exist_ok=True)

    # ---- registry
    def list(self):
        out = []
        for d in sorted(os.listdir(ROOT)):
            try:
                with open(os.path.join(ROOT, d, "app.json")) as f: m = json.load(f)
                m["running"] = self.running == m["id"]; out.append(m)
            except (OSError, ValueError): pass
        return out

    def get(self, app_id): return next((a for a in self.list() if a["id"] == app_id), None)

    def save(self, name, target, filename, data, offset=None, stock=False):
        if target not in TARGETS: raise ValueError("target must be one of " + ", ".join(TARGETS))
        app_id = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")[:32] or "app"
        if stock: app_id = "stock-" + target
        folder = os.path.join(ROOT, app_id); os.makedirs(folder, exist_ok=True)
        fname = os.path.basename(filename) or "app.bin"
        with open(os.path.join(folder, fname), "wb") as f: f.write(data)
        m = {"id": app_id, "name": name, "target": target, "file": fname, "size": len(data), "stock": stock, "uploaded": time.strftime("%Y-%m-%d %H:%M")}
        if offset: m["offset"] = offset
        with open(os.path.join(folder, "app.json"), "w") as f: json.dump(m, f)
        self.push_launcher(); return m

    def delete(self, app_id):
        if self.running == app_id: self.stop()
        if self.get(app_id): shutil.rmtree(os.path.join(ROOT, app_id), ignore_errors=True)
        self.push_launcher()

    def push_launcher(self):
        """send the app list to the GIGA's APPS page:  L,<count>  then  L,<index>,<id>,<target>,<name>"""
        apps = self.list()[:10]; self.giga.send("L,%d" % len(apps))
        for i, a in enumerate(apps): self.giga.send("L,%d,%s,%s,%s" % (i, a["id"], a["target"], a["name"][:22]))

    # ---- launching
    def _say(self, msg): self.log.append("%s  %s" % (time.strftime("%H:%M:%S"), msg)); del self.log[:-300]; self.state.set("apps.last", msg)

    def launch(self, app_id):
        a = self.get(app_id)
        if not a: return False, "no such app"
        path = os.path.join(ROOT, a["id"], a["file"]); self.state.set("ui.toast", ("launching " + a["name"], time.time()))
        if a["target"] == "linux": return self._run_linux(a, path)
        if a["target"] == "esp32": threading.Thread(target=self._flash_esp32, args=(a, path), daemon=True).start(); return True, "flashing"
        with open(path, "rb") as f: data = f.read()
        return self.ota.start(a["target"], data)

    def _run_linux(self, a, path):
        self.stop(); os.chmod(path, 0o755)
        cmd = [sys.executable, "-u", path] if path.endswith(".py") else ["bash", path] if path.endswith(".sh") else [path]
        self.log = []; self._say("$ " + " ".join(cmd))
        self.proc = subprocess.Popen(cmd, cwd=os.path.dirname(path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        self.running = a["id"]; proc = self.proc
        def pump():
            for line in proc.stdout: self._say(line.rstrip()[:240])
            self._say("exited with code %s" % proc.wait())
            if self.proc is proc: self.running = None
        threading.Thread(target=pump, daemon=True).start(); return True, "started"

    def stop(self):
        p = self.proc
        if p and p.poll() is None:
            try: os.killpg(p.pid, 15)
            except (OSError, AttributeError): p.terminate()
        self.running = None

    def esp32_port(self):
        port = str(self.cfg.get("apps", {}).get("esp32_port", "auto"))
        if port != "auto": return port                                # /dev/ttyUSB0, or a network port: rfc2217://host:port, socket://host:port
        from serial.tools import list_ports
        return next((p.device for p in list_ports.comports() if p.vid in ESP_VIDS), None)

    def _flash_esp32(self, a, path):
        with self.lock:
            self.log = []; port = self.esp32_port()
            if not port: self._say("no ESP32 serial port found (set apps.esp32_port in config.yaml)"); return
            offset = a.get("offset") or ("0x0" if any(k in a["file"].lower() for k in ("merged", "factory", "full")) else "0x10000")   # app image unless it is a merged one
            cmd = expand(self.cfg.get("apps", {}).get("esptool", sys.executable + " -m esptool")) + " --port %s --baud %s write_flash %s %s" % (
                port, self.cfg.get("apps", {}).get("esp32_baud", 460800), offset, path)
            self._say("$ " + cmd)
            p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                if line.strip(): self._say(line.rstrip()[:200])
            self._say("esp32 flash %s" % ("ok" if p.wait() == 0 else "FAILED"))

    def status(self): return {"apps": self.list(), "running": self.running, "log": self.log[-80:], "esp32_port": self.esp32_port(), "ota": self.ota.status()}
