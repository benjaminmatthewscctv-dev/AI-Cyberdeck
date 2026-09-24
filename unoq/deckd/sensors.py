"""Sensors, read from the UNO Q's worker service (unoq/worker).

The Modulino Thermo and Movement hang off the UNO Q's Qwiic connector and are only reachable through that board's arduino-router
socket. Reading them over HTTP instead of that socket is what lets the rest of the deck move: deckd reads sensors the same way whether
it runs on the UNO Q itself (worker on localhost) or on the Pi 5 (worker across the network).

Set `sensors.worker_url` in config.yaml. The worker owns the microcontroller reset watchdog, so nothing here needs to know about it.
"""
import http.client, json, threading, time, urllib.request, urllib.error


class Sensors(threading.Thread):
    def __init__(self, cfg, state):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state

    @property
    def url(self):
        return str(self.cfg.get("sensors", {}).get("worker_url") or "http://127.0.0.1:8090").rstrip("/")

    def run(self):
        while True:
            period = 1.0 / max(0.2, float(self.cfg.get("sensors", {}).get("poll_hz", 5)))
            try:
                with urllib.request.urlopen(self.url + "/sensors", timeout=4) as r:
                    d = json.load(r)
                if d.get("ok"):
                    if d.get("thermo"): self.state.update("thermo", d["thermo"])
                    if d.get("move"): self.state.update("move", d["move"])
                    if d.get("gps"): self.state.update("gps", d["gps"])         # the GPS module on the UNO Q's D0/D1 (+ its compass)
                    self.state.set("links.mcu", True); self.state.set("links.mcu_error", None)
                else:
                    self.state.set("links.mcu", False); self.state.set("links.mcu_error", d.get("error"))
                time.sleep(period)
            except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
                self.state.set("links.mcu", False)
                self.state.set("links.mcu_error", "worker unreachable at %s (%s)" % (self.url, str(e)[:60]))
                time.sleep(3.0)
