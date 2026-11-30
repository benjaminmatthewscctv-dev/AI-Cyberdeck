"""The HM01 GPS node (hm01_node/: UNO R4 WiFi + salvaged AEE HM01-GPS board, u-blox MAX-6Q + MS5607).
It finds deckd by the same UDP broadcast the GIGA uses (47800) and sends one datagram per update to UDP 47804:
    DECKGPS,<net.token>,{"id":"hm01","fw":"0.1","fix":1,"lat":34.7304,"lon":-86.5861,"alt":190.2,"sats":7,"inview":11,
                         "hdop":1.2,"knots":0.1,"course":0.0,"utc":"164655.00","date":"291126","hz":5,"rssi":-61,"up":1234}
Everything lands under  hm01.*  and  links.hm01 ; while the node has a fix (and gpsnode.feed_gps is on) it also fills  gps.*
in the same shape the GIGA uses, so the dashboard's gps widgets show it."""
import socket, threading, time, json, hmac

PORT = 47804


class GpsNode(threading.Thread):
    def __init__(self, cfg, state):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state; self.seen = 0; self.packets = 0; self.rejected = 0

    @property
    def token(self): return str(self.cfg.get("net", {}).get("token") or "")
    @property
    def opts(self): return self.cfg.get("gpsnode") or {}
    @property
    def online(self): return time.time() - self.seen < 10

    def handle(self, data, ip):
        """One datagram. Returns True if it was accepted (split out so tools/sim_hm01.py and tests can call it)."""
        head, sep, body = data.partition(b",")
        tok, sep2, payload = body.partition(b",")
        if head != b"DECKGPS" or not sep or not sep2 or not self.token or not hmac.compare_digest(tok, self.token.encode()):
            self.rejected += 1; return False
        try: d = json.loads(payload.decode("utf-8"))
        except ValueError: self.rejected += 1; return False
        if not isinstance(d, dict): self.rejected += 1; return False
        self.seen = time.time(); self.packets += 1
        d["ip"] = ip; d["packets"] = self.packets
        self.state.update("hm01", d); self.state.set("links.hm01", True)
        if self.opts.get("feed_gps", True) and int(d.get("fix", 0) or 0) > 0:
            try:
                knots = float(d.get("knots", 0) or 0); alt = float(d.get("alt", 0) or 0)
                self.state.update("gps", {"fix": int(d["fix"]), "lat": float(d["lat"]), "lon": float(d["lon"]), "alt": alt, "sats": int(d.get("sats", 0)),
                                          "knots": knots, "course": float(d.get("course", 0) or 0), "utc": str(d.get("utc", "")), "date": str(d.get("date", "")),
                                          "mph": knots * 1.15078, "kmh": knots * 1.852, "alt_ft": alt * 3.28084, "source": "hm01"})
            except (KeyError, TypeError, ValueError): pass
        return True

    def run(self):
        port = int(self.opts.get("port", PORT))
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("", port)); s.settimeout(2)
        while True:
            try: data, addr = s.recvfrom(1024)
            except socket.timeout: self.state.set("links.hm01", self.online); continue
            except OSError: time.sleep(1); continue
            self.handle(data, addr[0])
