# c5-camera - the mobile node's camera on deckhub

The mobile node's camera is the camera/WiFi board of a SkyViper V2450GPS drone (a Sonix SN986 board running SkyRocket/ArduPilot
firmware), wired to the ESP32-C5 dev board's TX/RX pins.

## What the camera board is (found 2026-09-23)

- **Wires:** MAVLink v2, 115200 8N1. It transmits on the pin labelled **TX** (GPIO11), so the C5 receives on 11 and sends on 12.
  It keeps asking for a flight controller's log (REMOTE_LOG_BLOCK_STATUS, msg 185, from sys 67 / comp 72). No video on the wires.
- **Video:** H.264 over RTSP, `rtsp://<camera>/media/stream2`, served over its WiFi.
- **WiFi:** its own network `SKYVIPER_3AFC80` (channel 9, WPA2) - it came up once the C5 sent flight-controller heartbeats. Or
  **station mode**: with `WIFI.TXT` in the root of its microSD it joins an existing network instead
  ([ArduPilot SkyViper developer notes](https://ardupilot.org/dev/docs/skyviper.html)).
- Other ports on it: 80 web UI (status.html, system.html, parameters.html), 2017 Sonix console.

## How the video gets to deckhub

```
SkyViper camera --WiFi "deck-cam" 192.168.77.2--> ESP32-C5 (hosts deck-cam, routes) --deck WiFi--> deckhub
                <--MAVLink heartbeat, UART----
```

- The C5 (c5_node/c5_csi 0.4) hosts **deck-cam** (WPA2, 192.168.77.0/24) next to its own WiFi link and routes between the two.
  The camera joins it in station mode: `c5_node/camera_sd/WIFI.TXT` (generated with the password; gitignored) goes in the root of
  the camera's microSD. So the camera follows the node to whatever network the C5 is on, and never needs the deck's WiFi password.
- The C5 sends the camera a MAVLink HEARTBEAT every second (it only brings its WiFi up when it sees a flight controller).
- **c5-camera** (this service, on deckhub):
  - keeps the route `192.168.77.0/24 via <deck-c5.local>` (follows the C5's address),
  - pulls the RTSP stream (1280x720 H.264, ~20 fps, ~1.6 Mbit/s) over UDP - over TCP the camera dropped the session after a
    few frames through the C5,
  - records it unchanged to the SSD: `~/camera/rec/YYYYmmdd-HHMMSS.ts`, 5-minute pieces, oldest deleted above 20 GB,
  - keeps a live snapshot in RAM (`/dev/shm/c5-camera/latest.jpg`, 4 per second) for dashboards and the AI side,
  - serves `http://100.100.233.56:8001/` (live view + status), `/stream.mjpg`, `/latest.jpg`, `/status.json`
    (Tailscale address and localhost only).

```
journalctl -u c5-camera -f          what it is doing
ip route show 192.168.77.0/24       the route through the C5
curl -s localhost:8001/status.json
```

Install: `/opt/c5-camera/c5_camera.py`, `/etc/systemd/system/c5-camera.service` (runs as techup-dev0 with CAP_NET_ADMIN for the
route). Settings in the unit: `CAMERA_MAX_GB`, `CAMERA_FPS`, `CAMERA_ROTATE` (live view only), `CAMERA_PORT`, `CAMERA_BIND`.
