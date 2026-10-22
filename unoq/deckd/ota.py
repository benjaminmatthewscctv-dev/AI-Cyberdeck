"""Over-the-air updates for every board of the deck, driven through the HTTP API (see tools/deckflash.py on the PC):
  giga    sketch .bin  -> WiFi service link -> UPDATE.BIN in the GIGA's QSPI -> applied by its bootloader
  gauge   firmware.bin -> the gauge's own USB self-updater ("w<len> <crc>"), over direct USB or tunnelled through the GIGA
  mcu     sketch folder (tar.gz) -> compiled and uploaded to the UNO Q's STM32U585 by arduino-cli on the Q itself
  deckd   tar.gz of this package -> unpacked over the install directory, then the service restarts
One job at a time; progress lines are kept for  GET /ota."""
import os, io, time, zlib, tarfile, tempfile, threading, subprocess, shutil, sys
import serial
from core import find_port, expand, HERE

ESC = b"\x1b"


class Ota:
    def __init__(self, cfg, state, gauge, net, av=None):
        self.av = av; self.cfg = cfg; self.state = state; self.gauge = gauge; self.net = net
        self.lock = threading.Lock(); self.lines = []; self.busy = False; self.result = None

    def log(self, msg):
        self.lines.append("%s  %s" % (time.strftime("%H:%M:%S"), msg)); del self.lines[:-200]
        self.state.set("ota.last", msg)

    def status(self): return {"busy": self.busy, "result": self.result, "log": self.lines[-60:]}

    def start(self, target, data):
        fn = {"giga": self._giga, "gauge": self._gauge, "mcu": self._mcu, "deckd": self._deckd, "av": self._av}.get(target)
        if not fn: return False, "unknown target " + target
        if not self.lock.acquire(blocking=False): return False, "another update is running"
        self.busy = True; self.result = None; self.lines = []; self.state.set("ota.target", target)
        def job():
            try: ok = fn(data); self.result = "ok" if ok else "failed"
            except Exception as e: self.log("error: %s" % e); self.result = "failed"
            finally: self.log("%s update %s" % (target, self.result)); self.busy = False; self.state.set("ota.target", ""); self.lock.release()
        threading.Thread(target=job, daemon=True).start()
        return True, "started"

    # ---- ESP32 audio/video satellite (WiFi update built into its firmware)
    def _av(self, data):
        self.log("AV satellite firmware, %d bytes" % len(data)); return self.av.update(data, self.log)

    # ---- GIGA
    def _giga(self, data):
        self.log("GIGA sketch, %d bytes" % len(data))
        self.gauge.pause.set()
        try: return self.net.ota_giga(data, self.log)
        finally: self.gauge.pause.clear()

    # ---- gauge (STM32F769 self-updater)
    def _gauge_session(self, write, read, data):
        crc = zlib.crc32(data) & 0xFFFFFFFF
        write(ESC + b"_j" + ESC + b"\\"); time.sleep(0.3); read(4096)                     # leave frame mode, drop stale bytes
        write(ESC + b"_" + b"w%d %08X" % (len(data), crc) + ESC + b"\\")
        reply = b""; t0 = time.time()
        while time.time() - t0 < 3 and b"send" not in reply: reply += read(200)
        self.log("gauge: " + reply.decode("latin-1").strip())
        if b"send" not in reply: return False
        for i in range(0, len(data), 4096):
            write(data[i:i + 4096])
            if (i // 4096) % 8 == 0: self.log("sent %d%%" % (i * 100 // len(data)))
        out = b""; t0 = time.time()
        while time.time() - t0 < 15 and not any(k in out for k in (b"programming", b"REJECTED", b"timed out")): out += read(500)
        self.log("gauge: " + out.decode("latin-1").strip())
        return b"programming" in out

    def _gauge(self, data):
        if len(data) > 512 * 1024: self.log("image larger than the gauge's update buffer"); return False      # app (256 KB) + the IAP sector
        self.log("gauge firmware, %d bytes" % len(data))
        self.gauge.pause.set(); time.sleep(0.5)
        try:
            port = find_port(0x0483, 0x5740, self.cfg["gauge"].get("port", "auto"))
            if port:
                self.log("gauge on USB (%s)" % port)
                try: self.gauge.ser and self.gauge.ser.close()
                except Exception: pass
                self.gauge.ser = None
                s = serial.Serial(port, 115200, timeout=0.1, write_timeout=20); s.dtr = True
                try: ok = self._gauge_session(s.write, s.read, data)
                finally: s.close()
            else:
                self.log("gauge behind the GIGA: opening the WiFi tunnel")
                with self.net.tunnel() as t: ok = self._gauge_session(t.write, lambda n: t.read(n, 0.1), data)
            if ok: self.log("the gauge is programming itself and will reboot (about 10 s)"); time.sleep(12)
            return ok
        finally: self.gauge.pause.clear()

    # ---- UNO Q microcontroller
    def _mcu(self, data):
        work = tempfile.mkdtemp(prefix="deck_mcu_"); sketch_root = None
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar: _safe_extract(tar, work)
            inos = [os.path.join(r, f) for r, _, fs in os.walk(work) for f in fs if f.endswith(".ino")]
            if not inos: self.log("no .ino in the archive"); return False
            name = os.path.splitext(os.path.basename(inos[0]))[0]           # arduino-cli wants <name>/<name>.ino
            sketch_root = tempfile.mkdtemp(prefix="deck_sketch_"); sketch = os.path.join(sketch_root, name); shutil.copytree(os.path.dirname(inos[0]), sketch)
            cmd = expand(self.cfg["ota"]["mcu_cmd"]).replace("{sketch}", sketch)
            self.log("$ " + cmd)
            p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                if line.strip(): self.log(line.rstrip()[:200])
            ok = p.wait() == 0
            if ok:                      # the new sketch only starts after an MCU reset (the upload alone leaves the old one running)
                rst = self.cfg["ota"].get("mcu_reset_cmd", "/opt/openocd/bin/arduino-reset.sh")
                if rst: self.log("$ " + rst); subprocess.call(rst, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            return ok
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if sketch_root: shutil.rmtree(sketch_root, ignore_errors=True)

    # ---- deckd itself
    def _deckd(self, data):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            names = tar.getnames()
            if not any(n.endswith("main.py") for n in names): self.log("archive does not look like deckd"); return False
            backup = HERE + ".bak"; shutil.rmtree(backup, ignore_errors=True); shutil.copytree(HERE, backup)
            _safe_extract(tar, HERE)
        self.log("%d files installed (previous version kept in %s), restarting" % (len(names), backup))
        def restart():
            time.sleep(1.5); cmd = self.cfg["ota"].get("restart_cmd")
            if cmd and subprocess.call(cmd, shell=True) == 0: return
            os.execv(sys.executable, [sys.executable] + sys.argv)
        threading.Thread(target=restart, daemon=True).start()
        return True


def _safe_extract(tar, dest):
    root = os.path.realpath(dest)
    for m in tar.getmembers():
        target = os.path.realpath(os.path.join(dest, m.name))
        if not (target == root or target.startswith(root + os.sep)) or m.issym() or m.islnk(): raise ValueError("unsafe path in archive: " + m.name)
    tar.extractall(dest)
