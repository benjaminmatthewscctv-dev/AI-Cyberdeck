#!/usr/bin/env python3
"""btlink - the cyberdeck's Bluetooth link to the phone (DeckD), the way Android Auto starts: a classic Bluetooth serial channel
(RFCOMM, the SPP profile) that needs no network at all, carries the small things, and tells the phone where the deck is on WiFi
for the big things (the globe, the camera).

Over the channel, one JSON object per line, both ways:
  Pi -> phone   {"t":"hello", name, version, ips:[...], wifi:{ssid, ip}, decknet:{ssid, psk, up}, http:8130}   on connect and on change
                {"t":"state", radar:{alert, band, strength, source}, nav:{active, dest, step_text, step_dist, eta, remaining},
                 programs:{name:state}, links:{giga, worker, phone}, t}                                        every 2 s
                {"t":"http", id, code, body}                                                                   answers
  phone -> Pi   {"t":"net", want:"decknet"|"auto"}   -> DeckNet up and held for the phone / back to the normal policy (pi/deck-net)
                {"t":"sensors", lat, lon, speed_mps, bearing, heading, pressure_hpa, acc, alt, t}  -> the deck's phone source
                {"t":"http", id, m:"GET"|"POST", p:"/programs/camera/start", body:{...}}            -> the cyberdeck app on :8130
                {"t":"ping"}                                                                          -> {"t":"pong"}
Pairing: this service runs a BlueZ agent that accepts pairing without a PIN ("just works") and keeps the adapter discoverable
and pairable, so the phone pairs once from Android's Bluetooth settings (the deck shows up under its hostname). The channel
is authenticated by the pairing (encrypted link); off-Pi HTTP still needs the deck token, which this bridge adds itself.

Needs: BlueZ (bluetoothd), python3-dbus, python3-gi (the GLib main loop); this user in the "bluetooth" group.
Run:  python3 btlink.py      (cyberdeck-bt.service, user unit; install.sh enables it)
"""
import json, os, socket, subprocess, sys, threading, time, urllib.request

APP = os.environ.get("DECK_APP_URL", "http://127.0.0.1:8130").rstrip("/")
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"
NAME = os.environ.get("DECK_BT_NAME") or socket.gethostname()
STATE_EVERY = float(os.environ.get("DECK_BT_STATE_S", "2"))

try:
    import dbus, dbus.service, dbus.mainloop.glib
    from gi.repository import GLib
except ImportError as e:
    print("btlink needs python3-dbus and python3-gi: sudo apt install python3-dbus python3-gi  (%s)" % e, file=sys.stderr); sys.exit(2)

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()
clients = {}            # path -> (socket, address)
lock = threading.Lock()


def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)


def http(method, path, body=None, timeout=8):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(APP + path, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e: return e.code, e.read().decode("utf-8", "ignore")
    except Exception as e: return 503, json.dumps({"error": str(e)[:80]})


def ips():
    try: return [x for x in subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=4).stdout.split() if ":" not in x]
    except Exception: return []


def wifi():
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "con", "show", "--active"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            name, typ, dev = (line.split(":") + ["", ""])[:3]
            if typ.endswith("wireless"): return {"ssid": name, "device": dev}
    except Exception: pass
    return {}


DECKNET_REQ = "/run/deck-net/req/want"


def net_request(want):
    """the phone's hand-off request to the deck-net service (root): decknet = bring the AP up and hold it; auto = normal policy"""
    if want not in ("decknet", "auto"): return False
    try:
        with open(DECKNET_REQ, "w") as f: f.write(want + "\n")
        log("deck-net request:", want); return True
    except OSError as e: log("deck-net request failed (is deck-net installed? run its install.sh with sudo):", e); return False


def decknet():
    """the deck's own WiFi (pi/deck-net): its name and passphrase so the phone can join it, and whether it is up right now"""
    psk = ""
    for p in ("/etc/deck-net/psk", os.path.expanduser("~/deck-stage/deck-net/psk.local")):
        try: psk = open(p).read().strip(); break
        except OSError: pass
    try: mode = open("/run/deck-net/mode").read().strip()
    except OSError: mode = ""
    w = wifi()
    try: want = open(DECKNET_REQ).read().strip()
    except OSError: want = ""
    return {"ssid": "DeckNet", "psk": psk, "up": mode == "offline" or w.get("ssid") == "DeckNet", "mode": mode, "ip": "10.42.0.1", "installed": os.path.isdir("/run/deck-net"), "request": want}


def hello():
    w = wifi()
    return {"t": "hello", "name": NAME, "version": "btlink 1.0", "ips": ips(), "wifi": {"ssid": w.get("ssid", ""), "ip": (ips() or [""])[0]}, "decknet": decknet(), "http": 8130, "t_pi": time.time()}


def state_frame():
    code, body = http("GET", "/state", timeout=4)
    if code != 200: return {"t": "state", "ok": False, "error": "deck app %s" % code}
    try: s = json.loads(body)
    except ValueError: return {"t": "state", "ok": False}
    r = s.get("radar") or {}; n = s.get("nav") or {}
    return {"t": "state", "ok": True, "t_pi": time.time(),
            "radar": {k: r.get(k) for k in ("alert", "band", "freq_ghz", "strength", "source", "count", "muted")},
            "nav": {k: n.get(k) for k in ("active", "status", "dest", "step_text", "step_dist", "remaining", "eta", "off_route", "fix")},
            "programs": {k: v.get("state") for k, v in (s.get("programs") or {}).items()},
            "links": {k: (s.get("links") or {}).get(k) for k in ("giga", "worker", "tailscale", "phone")}, "deck_net": s.get("deck_net"),
            "ai": (s.get("ai") or {}).get("status"), "toast": (s.get("toast") or [None])[0] if isinstance(s.get("toast"), list) else None}


def send(sock, obj):
    try: sock.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode()); return True
    except OSError: return False


def handle_line(sock, line):
    try: m = json.loads(line)
    except ValueError: return
    t = m.get("t")
    if t == "ping": send(sock, {"t": "pong", "t_pi": time.time()})
    elif t == "sensors":
        body = {k: m.get(k) for k in ("lat", "lon", "speed_mps", "bearing", "heading", "pressure_hpa", "acc", "alt", "t", "fix") if m.get(k) is not None}
        http("POST", "/phone/sensors", body, timeout=3)
    elif t == "http":
        code, body = http(str(m.get("m") or "GET").upper(), str(m.get("p") or "/state"), m.get("body") if m.get("m", "GET").upper() == "POST" else None)
        send(sock, {"t": "http", "id": m.get("id"), "code": code, "body": body[:60000]})
    elif t == "hello": send(sock, hello())
    elif t == "net": send(sock, {"t": "net", "want": m.get("want"), "ok": net_request(str(m.get("want") or ""))})


def serve_client(path, sock, address):
    log("phone connected:", address)
    with lock: clients[path] = (sock, address)
    send(sock, hello())
    sock.settimeout(1.0); buf = b""; last_state = 0; last_hello = time.time(); last_net = (decknet().get("up"), wifi().get("ssid"))
    try:
        while True:
            try:
                chunk = sock.recv(4096)
                if not chunk: break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip(): handle_line(sock, line.decode("utf-8", "ignore"))
            except socket.timeout: pass
            now = time.time()
            if now - last_state >= STATE_EVERY:
                last_state = now
                if not send(sock, state_frame()): break
            if now - last_hello >= 30: last_hello = now; send(sock, hello())
            if now - last_state < 0.5:                                     # right after a state frame: did the WiFi picture change? then a fresh hello
                cur = (decknet().get("up"), wifi().get("ssid"))
                if cur != last_net: last_net = cur; last_hello = now; send(sock, hello())
    except OSError as e: log("link error:", e)
    finally:
        with lock: clients.pop(path, None); alone = not clients
        try: sock.close()
        except OSError: pass
        log("phone disconnected:", address)
        if alone and os.path.exists(DECKNET_REQ): net_request("auto")      # the phone is gone: the deck goes back to looking for known networks


class Agent(dbus.service.Object):
    """BlueZ pairing agent: no PIN, accept everything ("just works") - the deck has no screen to type on in the car"""
    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid): log("authorize", uuid, "for", device)
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device): return "0000"
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device): return dbus.UInt32(0)
    @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey): log("pairing confirmed for", device, "passkey", int(passkey))
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device): log("pairing authorized for", device)
    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self): pass


class Profile(dbus.service.Object):
    """the SPP server: BlueZ registers the SDP record and hands each phone connection in as a socket"""
    @dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
    def Release(self): pass
    @dbus.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
    def NewConnection(self, path, fd, properties):
        sock = socket.socket(fileno=os.dup(fd.take()))
        threading.Thread(target=serve_client, args=(str(path), sock, str(path).split("/")[-1].replace("dev_", "").replace("_", ":")), daemon=True).start()
    @dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
    def RequestDisconnection(self, path):
        with lock: c = clients.get(str(path))
        if c:
            try: c[0].shutdown(socket.SHUT_RDWR)
            except OSError: pass


def adapter_setup():
    om = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
    for path, ifaces in om.GetManagedObjects().items():
        if "org.bluez.Adapter1" in ifaces:
            props = dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
            props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
            props.Set("org.bluez.Adapter1", "Alias", dbus.String(NAME))
            props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
            props.Set("org.bluez.Adapter1", "PairableTimeout", dbus.UInt32(0))
            props.Set("org.bluez.Adapter1", "DiscoverableTimeout", dbus.UInt32(0))
            props.Set("org.bluez.Adapter1", "Discoverable", dbus.Boolean(True))
            log("adapter", path, "as", NAME, "- discoverable and pairable"); return path
    raise RuntimeError("no Bluetooth adapter")


def main():
    adapter_setup()
    agent = Agent(bus, "/cyberdeck/agent")
    am = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"), "org.bluez.AgentManager1")
    am.RegisterAgent("/cyberdeck/agent", "NoInputNoOutput"); am.RequestDefaultAgent("/cyberdeck/agent")
    profile = Profile(bus, "/cyberdeck/spp")
    pm = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"), "org.bluez.ProfileManager1")
    pm.RegisterProfile("/cyberdeck/spp", SPP_UUID, {"Name": dbus.String("cyberdeck link"), "Role": dbus.String("server"), "Channel": dbus.UInt16(22),
                                                   "RequireAuthentication": dbus.Boolean(True), "RequireAuthorization": dbus.Boolean(False), "AutoConnect": dbus.Boolean(True)})
    log("SPP profile registered (channel 22); waiting for DeckD")
    GLib.MainLoop().run()


if __name__ == "__main__": main()
