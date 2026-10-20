#!/usr/bin/env python3
"""Root console on the car screen ("Gemini", Sunplus SPHE8368 CarPlay/Android Auto display) through the GIGA's SNIFF page.

Wiring: the screen's console TX -> GIGA D15 (sniffer RX), the screen's console RX -> GIGA D14 (Serial4 TX, 3.3 V: measure the
screen's line first), GND shared. GIGA firmware 0.39+ (U,TX). The console runs at 921600 and boots to `root@Gemini:/#`.

  python3 ~/gemini_console.py                  interactive: type a command, see what comes back (Ctrl-D to quit)
  python3 ~/gemini_console.py run "uname -a"   one command, print the reply
  python3 ~/gemini_console.py inventory        the survey for making it BIMO's head -> ~/sniff/gemini_inventory.txt

Replies come from the deck app's sniff stream (~/sniff/sniff_*.bin, the newest file); writes go to POST :8130/sniff {tx}.
"""
import glob, json, os, sys, time, urllib.request

DECK = "http://127.0.0.1:8130"
BAUD = 921600
INVENTORY = [
    "uname -a", "cat /proc/cpuinfo | head -12", "free", "df -h", "cat /proc/mtd", "mount",
    "ls /bin /sbin /usr/bin /usr/sbin /usr/local/bin | tr '\\n' ' '",
    "busybox --list 2>/dev/null | tr '\\n' ' '",
    "ls -la /application /application/bin /application/lib 2>/dev/null | head -60",
    "ps", "ifconfig -a", "cat /etc/hostapd*.conf /var/run/hostapd*.conf /tmp/*hostapd* 2>/dev/null | head -40",
    "ls /etc/init.d; cat /etc/inittab 2>/dev/null | head -30",
    "which wpa_supplicant wpa_cli iw iwconfig udhcpc telnetd dropbear sshd nc wget curl aplay amixer fbset python3 lua 2>/dev/null",
    "cat /proc/asound/cards 2>/dev/null; ls /dev/snd 2>/dev/null",
    "cat /sys/class/graphics/fb0/virtual_size /sys/class/graphics/fb0/bits_per_pixel 2>/dev/null",
    "ls /dev/input; cat /proc/bus/input/devices | grep -E 'Name|Handlers'",
    "cat /proc/cmdline",
]


def post(path, body):
    req = urllib.request.Request(DECK + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=8).read() or b"{}")


def newest():
    files = sorted(glob.glob(os.path.expanduser("~/sniff/sniff_*.bin")), key=os.path.getmtime)
    return files[-1] if files else None


class Reader:
    """follows the deck app's capture files (a new one starts after 10 s of quiet)"""
    def __init__(self):
        self.f = newest(); self.pos = os.path.getsize(self.f) if self.f else 0

    def read(self):
        out = b""
        n = newest()
        if n and n != self.f:
            if self.f:
                with open(self.f, "rb") as fh: fh.seek(self.pos); out += fh.read()
            self.f, self.pos = n, 0
        if self.f:
            with open(self.f, "rb") as fh: fh.seek(self.pos); chunk = fh.read(); self.pos += len(chunk); out += chunk
        return out


def setup():
    post("/sniff", {"cmd": "baud=%d" % BAUD}); post("/sniff", {"cmd": "on"}); time.sleep(0.5)


def run(cmd, wait=2.5, rd=None):
    rd = rd or Reader(); rd.read()
    post("/sniff", {"tx": cmd + "\n"})
    got, quiet_since, t0 = b"", time.time(), time.time()
    while time.time() - t0 < wait + 15:
        b = rd.read()
        if b: got += b; quiet_since = time.time()
        elif got and time.time() - quiet_since > wait: break
        elif not got and time.time() - t0 > wait * 3: break
        time.sleep(0.2)
    return got.decode("utf-8", "replace")


def main():
    a = sys.argv[1:]
    setup()
    if a[:1] == ["run"]:
        print(run(" ".join(a[1:])))
    elif a[:1] == ["inventory"]:
        out = []
        for c in INVENTORY:
            r = run(c, wait=3.0); out.append("### " + c + "\n" + r); print("### " + c); print(r[-1500:])
        fn = os.path.expanduser("~/sniff/gemini_inventory.txt")
        with open(fn, "w") as f: f.write("\n".join(out))
        print("saved", fn)
    else:
        rd = Reader(); print("console on the car screen (Ctrl-D quits)")
        for line in sys.stdin:
            print(run(line.rstrip("\n"), rd=rd), end="", flush=True)


if __name__ == "__main__":
    main()
