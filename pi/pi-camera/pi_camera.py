#!/usr/bin/env python3
"""pi-camera - deckhub's own camera on the Pi 5's CAM port: a live snapshot, and (2026-10-21) take recording for the STUDIO tab.

Camera (since 2026-09-24): a 5 MP ultrawide OV5647 module - found by camera_auto_detect, driven by libcamera's standard
ov5647.json tuning (checked against ov5647_noir.json: this module has an IR filter, the standard file gives the natural colours).
The sensor runs its full-field binned 1296x972 mode (the whole ultrawide view, like the 640x480 mode before it), YUV420 so the
H.264 encoder can take it straight; snapshots are made from the same frames.

Keeps /dev/shm/pi-camera/latest.jpg fresh (640x480, twice a second; RAM, not the SSD) for the gauge dashboard and the CAM tab.
The camera is exclusive: while this runs, rpicam-* commands cannot open it (stop the service first).

Recording (the cyberdeck app's STUDIO tab, studio.py): a control file /dev/shm/pi-camera/record.json
  {"action": "start", "path": "/dev/shm/pi-camera/deck-cam_....mp4"}   starts H.264 (software on the Pi 5, ~1 MP 30 fps) into that
  {"action": "stop"}                                                   file; status in record.status.json: recording | done (with
  dur) | error. The deck app then uploads the file to the ScrapWired hub as a take. Recording stops by itself after MAX_REC_S.

Stall watchdog: when the sensor stops delivering ("Camera frontend has timed out", 2026-09-27: capture_array then blocked for 6 h
and the service looked healthy), the process exits after STALL_S without a frame and systemd / the deck app starts it again.
  journalctl -u pi-camera -f
"""
import json, os, threading, time
from PIL import Image
from picamera2 import Picamera2
from picamera2.encoders import H264Encoder
from picamera2.outputs import FfmpegOutput

OUT_DIR = "/dev/shm/pi-camera"
OUT = OUT_DIR + "/latest.jpg"
CTL = OUT_DIR + "/record.json"
STATUS = OUT_DIR + "/record.status.json"
PERIOD_S = float(os.environ.get("PI_CAMERA_PERIOD_S", "0.5"))
SIZE = (1296, 972)                                       # OV5647 full-field 2x2 binned mode
SNAP = (640, 480)
STALL_S = float(os.environ.get("PI_CAMERA_STALL_S", "20"))
MAX_REC_S = float(os.environ.get("PI_CAMERA_MAX_REC_S", "1200"))
BITRATE = int(os.environ.get("PI_CAMERA_BITRATE", str(6_000_000)))
last_frame = time.time()
rec = {"state": "idle"}


def watchdog():
    while True:
        time.sleep(5)
        if time.time() - last_frame > STALL_S:
            print("pi-camera: no frame for %.0f s - exiting so systemd restarts the camera" % (time.time() - last_frame), flush=True)
            os._exit(1)


def status(**kw):
    rec.update(kw)
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f: json.dump(rec, f)
    os.replace(tmp, STATUS)


def control(cam):
    """the deck app's start / stop requests (the file is consumed once read)"""
    try:
        d = json.load(open(CTL)); os.remove(CTL)
    except (OSError, ValueError):
        return
    act = d.get("action")
    if act == "start" and rec.get("state") != "recording":
        path = str(d.get("path") or os.path.join(OUT_DIR, time.strftime("deck-cam_%Y%m%d-%H%M%S.mp4")))
        try:
            enc = H264Encoder(bitrate=BITRATE)
            cam.start_encoder(enc, FfmpegOutput(path))
            rec.clear(); status(state="recording", path=path, started=time.time())
            print("pi-camera: recording -> %s" % path, flush=True)
        except Exception as e:
            rec.clear(); status(state="error", path=path, error=str(e)[:200]); print("pi-camera: record failed: %s" % e, flush=True)
    elif act == "stop" and rec.get("state") == "recording":
        stop_recording(cam)


def stop_recording(cam):
    try:
        cam.stop_encoder()
        status(state="done", dur=round(time.time() - rec.get("started", time.time()), 2), finished=time.time())
        print("pi-camera: recording done (%s s)" % rec.get("dur"), flush=True)
    except Exception as e:
        status(state="error", error=str(e)[:200])


def main():
    global last_frame
    os.makedirs(OUT_DIR, exist_ok=True)
    threading.Thread(target=watchdog, daemon=True).start()
    cam = Picamera2()
    # main = YUV420 for the H.264 encoder; snapshots come from a second, RGB "lores" stream (the Pi 5's ISP allows RGB there; picamera2's
    # make_image cannot read YUV420). If this Pi refuses an RGB lores stream, fall back to RGB main only: snapshots work, no recording.
    can_record = True
    try:
        cam.configure(cam.create_video_configuration(main={"size": SIZE, "format": "YUV420"}, lores={"size": SNAP, "format": "RGB888"}, buffer_count=4))
    except Exception as e:
        print("pi-camera: no RGB lores stream (%s) - snapshots only, recording off" % str(e)[:120], flush=True)
        can_record = False
        cam.configure(cam.create_video_configuration(main={"size": SNAP, "format": "RGB888"}, buffer_count=2))
    cam.start(); time.sleep(1.0)
    print("pi-camera: %s at %dx%d, snapshot every %.1f s -> %s, takes %s" % (cam.camera_properties.get("Model", "?"), SIZE[0], SIZE[1], PERIOD_S, OUT, "on request" if can_record else "OFF"), flush=True)
    snap_stream = "lores" if can_record else "main"
    while True:
        t0 = time.time()
        if can_record: control(cam)
        else:
            try: os.remove(CTL); status(state="error", error="this camera build cannot record (no RGB lores stream)")
            except OSError: pass
        frame = cam.capture_array(snap_stream)                   # RGB888 in picamera2 is BGR byte order
        Image.fromarray(frame[:, :, ::-1]).save(OUT + ".tmp", "JPEG", quality=80)
        os.replace(OUT + ".tmp", OUT); last_frame = time.time()
        if rec.get("state") == "recording" and time.time() - rec.get("started", 0) > MAX_REC_S:
            print("pi-camera: recording hit the %d s limit" % MAX_REC_S, flush=True); stop_recording(cam)
        time.sleep(max(0.05, PERIOD_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
