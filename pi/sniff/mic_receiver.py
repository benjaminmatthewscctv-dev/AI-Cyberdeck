#!/usr/bin/env python3
# USB stream receiver (deckhub). Resolves the GIGA port BY BOARD NAME (ttyACM
# numbers shuffle on reconnect). The GIGA streams over USB only while a REC/->Pi
# toggle is on; each stream starts with an 8-byte marker:
#   "WAVE16K\n" -> 16-bit/16kHz mono PCM -> ~/mic_rec/mic_*.wav
#   "SNIFRAW\n" -> raw UART sniff capture -> ~/mic_rec/sniff_*.bin
# A >1.5 s gap closes the current file. Stdlib only, self-healing.
import os, select, wave, datetime, subprocess, time
ACLI = os.path.expanduser("~/.local/bin/arduino-cli")
RATE = 16000
REC = os.path.expanduser("~/mic_rec"); os.makedirs(REC, exist_ok=True)
GAP = 1.5; MIN_WAV = RATE; MIN_BIN = 16

def find_giga():
    try:
        out = subprocess.run([ACLI, "board", "list"], capture_output=True, text=True, timeout=8).stdout
        for line in out.splitlines():
            if "Arduino Giga" in line and "/dev/ttyACM" in line:
                return line.split()[0]
    except Exception: pass
    return None

def openport():
    p = find_giga()
    if not p: return None
    subprocess.run(["stty", "-F", p, "raw", "-echo"], stderr=subprocess.DEVNULL)
    try: return os.open(p, os.O_RDONLY | os.O_NONBLOCK)
    except Exception: return None

def logstat(msg):
    with open(os.path.join(REC, "receiver.log"), "a") as f:
        f.write("%s %s\n" % (datetime.datetime.now().isoformat(timespec="seconds"), msg))
def tstamp(): return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

logstat("receiver start")
while True:
    fd = None; mode = None; hdr = b""; f = None; path = None; nbytes = 0; lastdata = time.time()
    try:
        fd = openport()
        if fd is None:
            time.sleep(3); continue
        while True:
            r, _, _ = select.select([fd], [], [], 0.5)
            now = time.time()
            if r:
                try: data = os.read(fd, 8192)
                except BlockingIOError: data = b"\x00wake"
                if data == b"":
                    raise OSError("device closed")
                if data and data != b"\x00wake":
                    if mode is None:
                        hdr += data
                        if len(hdr) >= 8:
                            first8, rest = hdr[:8], hdr[8:]
                            if first8 == b"WAVE16K\n":   mode = "wav"; payload = rest
                            elif first8 == b"SNIFRAW\n":  mode = "bin"; payload = rest
                            else:                         mode = "wav"; payload = hdr
                            if mode == "wav":
                                path = os.path.join(REC, "mic_%s.wav" % tstamp())
                                f = wave.open(path, "wb"); f.setnchannels(1); f.setsampwidth(2); f.setframerate(RATE)
                                f.writeframes(payload)
                            else:
                                path = os.path.join(REC, "sniff_%s.bin" % tstamp())
                                f = open(path, "wb"); f.write(payload)
                            nbytes = len(payload); logstat("recording %s -> %s" % (mode, os.path.basename(path)))
                    else:
                        if mode == "wav": f.writeframes(data)
                        else: f.write(data)
                        nbytes += len(data)
                    lastdata = now
            if f is not None and now - lastdata > GAP:
                f.close()
                keep = nbytes >= (MIN_WAV if mode == "wav" else MIN_BIN)
                if keep:
                    dur = nbytes / 2.0 / RATE if mode == "wav" else 0
                    logstat("saved %s (%d KB%s)" % (os.path.basename(path), nbytes // 1024, ", %.1fs" % dur if mode == "wav" else ""))
                else:
                    try: os.remove(path)
                    except OSError: pass
                    logstat("dropped short %s" % mode)
                mode = None; hdr = b""; f = None; path = None; nbytes = 0
    except Exception as e:
        try:
            if f is not None: f.close()
        except Exception: pass
        try:
            if fd is not None: os.close(fd)
        except Exception: pass
        logstat("reopen (%s)" % type(e).__name__)
        time.sleep(2)
