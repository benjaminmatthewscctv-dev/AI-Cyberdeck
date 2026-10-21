#!/usr/bin/env python3
"""display_audio.py - the deck's audio on the BIMO display (speaker + the car's line-out) and the
deck as a relay for the phone app ("via cyberdeck" mode).

  sink       a PipeWire/Pulse null sink "bimo_display" is created on this Pi. Anything played to it
             (paplay -d bimo_display x.wav, the deck's voice through play_out.sh) is captured from its
             monitor with parec as S16LE mono 16 kHz and streamed to the display's TCP 5835 (audio.c).
             Silence is not sent: the display stops its outputs between prompts.
  relay      this Pi also listens on 5833 (mirror), 5834 (hub) and 5836 (update) and forwards those
             connections to the display, and on 5835 where incoming PCM (the phone's media) is played
             into the bimo_display sink - so it mixes with the deck's voice and reaches the display on
             the one audio link. The phone app points at this Pi's address in "via cyberdeck" mode;
             the laptop / home PC reach the display's update port through the Pi the same way
             (bimo-update.py --host <pi>).
  display    found like display_map.py: ~/bimo/.display_host, the beacon, a subnet scan.
Unit: deck-display-audio.service. Log: ~/cyberdeck/logs/display_audio.log (journal when run by systemd).
"""
import os, socket, subprocess, sys, threading, time

HOME = os.path.expanduser("~")
HOST_FILE = os.path.join(HOME, "bimo", ".display_host")
SINK = "bimo_display"
PORT_AUDIO, RELAY_PORTS = 5835, (5833, 5834, 5836)
CHUNK = 640                       # 20 ms of S16LE mono 16 kHz
SILENCE = 120                     # |sample| below this is silence
TAIL_S = 1.5                      # keep sending this long after the last sound: pauses between words stay in the stream (no re-buffering gaps)
DISPLAY = {"ip": None}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, flush=True)


def ensure_sink():
    try:
        out = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=10).stdout
    except Exception as e:
        log("pactl: %s" % e); return False
    if SINK in out: return True
    r = subprocess.run(["pactl", "load-module", "module-null-sink", "sink_name=" + SINK,
                        "sink_properties=device.description=BIMO-Display", "rate=16000", "channels=1"],
                       capture_output=True, text=True)
    log("created sink %s (%s)" % (SINK, (r.stdout or r.stderr).strip()[:60]))
    return r.returncode == 0


def own_addresses():
    """this Pi's own IPv4 addresses: the relay listens on the display's ports, so a scan or a stale note could point at ourselves
    and the audio loop would feed its own sink back into itself (a feedback howl)"""
    own = {"127.0.0.1", "::1"}
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) > 3 and parts[2] == "inet": own.add(parts[3].split("/")[0])
    except Exception: pass
    return own


def port_open(ip, port, timeout=1.2):
    try:
        s = socket.create_connection((ip, port), timeout=timeout); s.close(); return True
    except OSError: return False


def find_display():
    own = own_addresses()
    try:
        ip = open(HOST_FILE).read().split()[0]
        if ip not in own and port_open(ip, PORT_AUDIO): return ip
    except (OSError, IndexError): pass
    for cand in ("192.168.7.1", "192.168.43.1"):
        if cand not in own and port_open(cand, PORT_AUDIO, 0.6): return cand
    try:
        sys.path.insert(0, os.path.join(HOME, "bimo"))
        from bimohub import discover
        info = discover(timeout=6.0)
        ip = (info or {}).get("ip") or (info or {}).get("host")
        if ip in own: log("discovery pointed at this Pi itself (%s): ignored" % ip); ip = None
        if ip and port_open(ip, PORT_AUDIO): return ip
    except Exception as e:
        log("beacon: %s" % str(e)[:80])
    return None


def loud(chunk):
    """any sample above the silence floor? (cheap check on every 4th sample)"""
    for i in range(0, len(chunk) - 1, 8):
        v = chunk[i + 1]
        if v > 0x7f: v -= 0x100
        if v > SILENCE >> 8 or v < -(SILENCE >> 8) - 1: return True
    return False


def stream_once(ip):
    s = socket.create_connection((ip, PORT_AUDIO), timeout=5)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    p = subprocess.Popen(["parec", "--device=%s.monitor" % SINK, "--format=s16le", "--rate=16000", "--channels=1",
                          "--latency-msec=40", "--raw"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    log("streaming %s.monitor -> %s:%d" % (SINK, ip, PORT_AUDIO))
    last_sound, sent, t0 = 0.0, 0, time.time()
    try:
        while True:
            chunk = p.stdout.read(CHUNK)
            if not chunk: raise RuntimeError("parec ended")
            now = time.time()
            if loud(chunk): last_sound = now
            if now - last_sound < TAIL_S:
                s.sendall(chunk); sent += len(chunk)
            elif now - t0 > 30 and int(now) % 30 == 0:
                s.sendall(b"\0\0")           # keep-alive: the display drops idle clients after 60 s
    finally:
        try: p.kill()
        except Exception: pass
        s.close()
        log("stream ended after %d s, %d KB sent" % (time.time() - t0, sent // 1024))


def audio_loop():
    while True:
        ip = find_display()
        if not ip:
            DISPLAY["ip"] = None; time.sleep(10); continue
        DISPLAY["ip"] = ip
        try: stream_once(ip)
        except Exception as e: log("audio link: %s" % str(e)[:100])
        time.sleep(3)


# ---------- relay: the phone (or a PC) talks to this Pi, the Pi talks to the display ----------
def pump(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d: break
            b.sendall(d)
    except OSError: pass
    finally:
        for x in (a, b):
            try: x.shutdown(socket.SHUT_RDWR)
            except OSError: pass


def relay_client(c, port):
    ip = DISPLAY["ip"] or find_display()
    if not ip: c.close(); return
    try:
        d = socket.create_connection((ip, port), timeout=8)
    except OSError as e:
        log("relay %d: display %s unreachable (%s)" % (port, ip, e)); c.close(); return
    for s in (c, d): s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    log("relay %d: %s -> %s" % (port, c.getpeername()[0], ip))
    threading.Thread(target=pump, args=(d, c), daemon=True).start()
    pump(c, d)
    c.close(); d.close()


def audio_in_client(c):
    """PCM from the phone -> the bimo_display sink (mixed with the deck's voice, forwarded by audio_loop)"""
    peer = c.getpeername()[0]
    p = subprocess.Popen(["pacat", "--playback", "-d", SINK, "--format=s16le", "--rate=16000", "--channels=1",
                          "--latency-msec=60", "--raw"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    log("audio in: %s -> %s" % (peer, SINK))
    n = 0
    try:
        while True:
            d = c.recv(8192)
            if not d: break
            p.stdin.write(d); n += len(d)
    except (OSError, BrokenPipeError): pass
    finally:
        try: p.stdin.close(); p.wait(timeout=2)
        except Exception: p.kill()
        c.close()
        log("audio in: %s done, %d KB" % (peer, n // 1024))


def listen(port, handler):
    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try: ls.bind(("", port)); ls.listen(4)
    except OSError as e:
        log("relay: cannot listen on %d (%s)" % (port, e)); return
    while True:
        c, peer = ls.accept()
        if peer[0] in own_addresses():                       # our own audio loop / a scan landing on ourselves: never relay that
            log("relay %d: refused a connection from this Pi itself" % port); c.close(); continue
        threading.Thread(target=handler, args=(c,), daemon=True).start()


def main():
    log("display_audio starting")
    for _ in range(30):
        if ensure_sink(): break
        time.sleep(5)
    for port in RELAY_PORTS:
        threading.Thread(target=listen, args=(port, lambda c, p=port: relay_client(c, p)), daemon=True).start()
    threading.Thread(target=listen, args=(PORT_AUDIO, audio_in_client), daemon=True).start()
    log("relaying %s and audio-in %d for the phone app" % (RELAY_PORTS, PORT_AUDIO))
    audio_loop()


if __name__ == "__main__":
    main()
