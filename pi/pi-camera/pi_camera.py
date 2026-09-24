#!/usr/bin/env python3
"""pi-camera - deckhub's own camera on the Pi 5's CAM port as a live snapshot.

Camera (since 2026-09-24): a 5 MP ultrawide OV5647 module - found by camera_auto_detect, driven by libcamera's standard
ov5647.json tuning (checked against ov5647_noir.json: this module has an IR filter, the standard file gives the natural colours).
640x480 uses the sensor's full-field binned mode, so the whole ultrawide view is kept. Earlier: IMX219 NoIR (Camera v2).

Keeps /dev/shm/pi-camera/latest.jpg fresh (640x480, twice a second; RAM, not the SSD) for the gauge dashboard and anything else
that wants a look at the bench. The camera is exclusive: while this runs, rpicam-* commands cannot open it (stop the service first).
  journalctl -u pi-camera -f
"""
import os, time
from picamera2 import Picamera2
from PIL import Image

OUT_DIR = "/dev/shm/pi-camera"
OUT = OUT_DIR + "/latest.jpg"
PERIOD_S = float(os.environ.get("PI_CAMERA_PERIOD_S", "0.5"))
SIZE = (640, 480)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    cam = Picamera2()
    cam.configure(cam.create_video_configuration(main={"size": SIZE, "format": "RGB888"}, buffer_count=2))
    cam.start(); time.sleep(1.0)
    print("pi-camera: %s at %dx%d every %.1f s -> %s" % (cam.camera_properties.get("Model", "?"), SIZE[0], SIZE[1], PERIOD_S, OUT), flush=True)
    while True:
        t0 = time.time()
        frame = cam.capture_array("main")                       # RGB888 in picamera2 is BGR byte order
        Image.fromarray(frame[:, :, ::-1]).save(OUT + ".tmp", "JPEG", quality=80)
        os.replace(OUT + ".tmp", OUT)
        time.sleep(max(0.05, PERIOD_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
