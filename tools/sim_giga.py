#!/usr/bin/env python3
"""Stand-in for the GIGA's WiFi side, for testing deckd without hardware: finds deckd by its UDP beacon, opens the control and
service connections, acknowledges display frames, and emulates both OTA receivers (the GIGA's own and the gauge self-updater
behind the tunnel).   python sim_giga.py <token>"""
import socket, sys, time, zlib

TOKEN = sys.argv[1] if len(sys.argv) > 1 else "simtest"
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); u.bind(("", 47800))
msg, addr = u.recvfrom(64); _, cp, dp = msg.decode().split(","); print("beacon", msg.decode(), "from", addr[0], flush=True)
HOST = addr[0]


def conn(port, kind):
    s = socket.create_connection((HOST, int(port))); s.sendall(("HELLO,%s,%s\n" % (TOKEN, kind)).encode()); return s

def rdline(s):
    line = b""
    while not line.endswith(b"\n"):
        b = s.recv(1)
        if not b: return None
        line += b
    return line.decode().strip()

def rdn(s, n):
    d = b""
    while len(d) < n:
        chunk = s.recv(n - len(d))
        if not chunk: raise OSError("closed")
        d += chunk
    return d


ctrl = conn(cp, "ctrl")
ctrl.sendall(b"H,deck_input,sim\nG,1,51.500000,-0.120000,35.0,9,2.50,90.0,120000,200926\nE,BTN,5\nI,M,5,5,0\n")
frames = 0
while True:
    sv = conn(dp, "service")
    try:
        while True:
            h = rdline(sv)
            if h is None: break
            if h[0] == "F":
                d = rdn(sv, int(h[1:])); assert d[:2] == b"\xff\xd8", "not a JPEG"; frames += 1; sv.sendall(b".\n")
                if frames <= 2 or frames % 20 == 0: print("frame %d, %d bytes" % (frames, len(d)), flush=True)
            elif h[0] == "O":
                n, crc = h[1:].split(","); d = rdn(sv, int(n)); ok = zlib.crc32(d) & 0xffffffff == int(crc, 16)
                print("GIGA OTA image %s bytes, crc %s" % (n, "ok" if ok else "BAD"), flush=True)
                sv.sendall(b"OK verified, rebooting into the new firmware\n" if ok else b"!crc mismatch, update discarded\n"); break
            elif h[0] == "T":
                buf = b""
                while b"\x1b_w" not in buf or not buf.endswith(b"\x1b\\"): buf += sv.recv(100)
                n, crc = buf.split(b"\x1b_w")[1][:-2].split(); sv.sendall(b"send %s bytes\r\n" % n)
                d = rdn(sv, int(n)); ok = zlib.crc32(d) & 0xffffffff == int(crc, 16)
                print("gauge firmware %d bytes through the tunnel, crc %s" % (int(n), "ok" if ok else "BAD"), flush=True)
                sv.sendall(b"verified, programming\r\n" if ok else b"REJECTED\r\n"); time.sleep(0.5); break
    except OSError as e: print("service link:", e, flush=True)
    sv.close(); time.sleep(1)
