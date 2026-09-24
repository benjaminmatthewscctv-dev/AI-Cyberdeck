# Wearable ground truth for the WiFi sensing

The C5 mobile node's CSI gives presence, breathing and heart rate *estimates*. To train and check models (on deckhub and the home
PC), they need reference readings with timestamps from a real wearable. This is that pipeline:

```
wearable -> Samsung Health / Fitbit / ... -> Health Connect (phone) -> Health Link app --Tailscale--> health-ingest (deckhub)
C5 CSI -> csi-dash (deckhub) -> csi-recorder: 5-min chunks while occupied -------------------------> ~/csi/captures
                                     csi-dataset (hourly): chunks x health samples by time -> ~/datasets/csi_health/index.parquet
home PC: tools/pull_dataset.py --Tailscale--> ~/deck-dataset (captures + index + all health samples)
```

## Phone: Health Link (android/health-link)

- Install from `http://100.100.233.56:8110/healthlink/HealthLink.apk` in the phone's browser (Tailscale on). Signed with the deck's
  release key, like Gauge Link.
- **Grant access** -> Health Connect asks for: heart rate, resting heart rate, HRV, respiratory rate, blood oxygen, body temperature,
  sleep, steps, exercise, plus "access data in the background" and "access past data". Read only.
- Enter the **deck token** once (the same one Gauge Link uses) and Save.
- **Samsung Health**: Samsung Health > Settings > Health Connect > allow it to share heart rate, sleep, steps, SpO2, exercise. Samsung
  Health's own SDK needs a Samsung partner approval, so Health Link reads what Samsung Health puts into Health Connect. For denser
  heart rate, set the watch to measure heart rate continuously.
- Syncs every 15 minutes (WorkManager, needs the background permission) and on **Sync now**. First sync reaches 30 days back; after
  that it uses Health Connect's change tokens, so late-arriving watch data and deletions are picked up too.
- Unsent readings wait in the app's private outbox until the deck confirms them. A second destination (home PC running
  `health_ingest.py`) can be added; it gets readings from the time it was added.

Build: `cd android/health-link && ./gradlew assembleRelease` (JAVA_HOME = Android Studio's jbr); publish by copying the APK to
deckhub `~/www/healthlink/`.

## deckhub services

| | |
|---|---|
| `health-ingest` | `/opt/health/health_ingest.py`, port 8002 on the Tailscale address + localhost only, deck token required (`~/.config/health-ingest/token`, same token as the gauge). SQLite `~/health/health.db` on the SSD: one row per reading, UTC ms, record id, source app, device. `/api/health/summary`, `/api/health/samples?type=&from=&to=&format=csv`, `/api/dataset/list`, `/api/dataset/file?path=`. |
| `csi-recorder` | keeps the dashboard recording (`/api/record/start|stop`) in 5-minute chunks while the room reads occupied (60 s hold against flicker); label `continuous`; oldest continuous chunks deleted above 60 GB (`CSI_MAX_GB`). Never touches a recording started by hand. ~50 MB per 5 minutes. |
| `csi-dataset.timer` | hourly: for every chunk, every health reading inside it -> a row with the chunk file and a frame range: the 30 s around an instant reading (heart rate, SpO2, HRV, ...), exactly the record's own span for an interval reading (steps - as steps/min, sleep stage, exercise). `~/datasets/csi_health/index.parquet` + `index.csv`. |

```
journalctl -u health-ingest -u csi-recorder -u csi-dataset -f
curl -H "X-Deck-Token: $(cat ~/.config/health-ingest/token)" http://100.100.233.56:8002/api/health/summary
```

## Home PC

`python tools/pull_dataset.py [dir]` (asks for the deck token, or `DECK_TOKEN=`): copies new/changed chunks, the index and all health
samples over Tailscale. A training loader takes each index row's `capture` + `frame_start:frame_end` from the parquet chunk (columns
`t_host`, `amp`, `phase`, `raw`, `rssi`, ...) and the row's `label_type`/`value` as the target.

## What the labels are (and are not)

Timestamps are UTC on both sides (the Pi and the phone are NTP-synced; wearables sync their clock from the phone). Wearable heart rate
is usually one reading per 1-10 minutes (continuous mode: about one per minute; during workouts, per second), respiratory rate often
only during sleep, SpO2 at night. These are window labels for the 30 s around each reading - good for training presence, rate
estimates and sleep/motion state, not a beat-by-beat reference.

## Checked (2026-09-24)

Samsung Health's newest heart rate (7:05 PM CDT, Sep 23) is stored as 00:05:00 UTC = 7:05:00 PM CDT; the Pi's clock is NTP-synced (offset ~27 ms) and matches this PC to the second; every dataset row's frames lie inside its record's time span (0.2 s tolerance). Frame times are arrival times at the Pi (a few ms after capture on the C5).
