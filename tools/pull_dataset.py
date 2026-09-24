#!/usr/bin/env python3
"""pull_dataset - copy the CSI + wearable dataset from deckhub to this machine (the home PC / laptop) for training.

Runs anywhere with Python 3 and Tailscale (nothing to install). Fetches, from deckhub's health-ingest (Tailscale only):
  captures/*.parquet + .meta.json    CSI chunks (every frame with t_host, amplitude, phase, raw I/Q)
  dataset/index.parquet, index.csv   one row per wearable reading inside a chunk: label type/value + the chunk's frame range
  health_samples.csv                 every wearable reading (all types), UTC milliseconds
Only new or changed files are downloaded; run it again to catch up.

  python pull_dataset.py [target dir]            default: ~/deck-dataset
  python pull_dataset.py --video                 also the SkyViper's recordings (camera_rec/, large)
  DECK_TOKEN=... python pull_dataset.py          or it asks for the deck token (not echoed)
  DECKHUB=http://100.100.233.56:8002             where health-ingest is
"""
import getpass, json, os, sys, time, urllib.parse, urllib.request

BASE = os.environ.get("DECKHUB", "http://100.100.233.56:8002").rstrip("/")
DEST = os.path.expanduser(next((a for a in sys.argv[1:] if not a.startswith("--")), "~/deck-dataset"))
TOKEN = os.environ.get("DECK_TOKEN") or getpass.getpass("deck token: ")


def get(endpoint, **q):
    url = BASE + endpoint + ("?" + urllib.parse.urlencode(q) if q else "")
    return urllib.request.urlopen(urllib.request.Request(url, headers={"X-Deck-Token": TOKEN}), timeout=60)


def main():
    os.makedirs(DEST, exist_ok=True)
    files = json.load(get("/api/dataset/list"))
    todo = []
    skip = () if "--video" in sys.argv else ("camera_rec/",)     # the camera's own video (~8 GB/day) only when asked
    files = [f for f in files if not f["path"].startswith(skip)]
    for f in files:
        local = os.path.join(DEST, *f["path"].split("/"))
        if os.path.exists(local) and os.path.getsize(local) == f["size"] and int(os.path.getmtime(local)) >= f["mtime"]: continue
        todo.append((f, local))
    total = sum(f["size"] for f, _ in todo)
    print("%d files on deckhub, %d to fetch (%.1f MB) -> %s" % (len(files), len(todo), total / 1e6, DEST))
    done, t0 = 0, time.time()
    for f, local in todo:
        os.makedirs(os.path.dirname(local), exist_ok=True)
        tmp = local + ".part"
        with get("/api/dataset/file", path=f["path"]) as r, open(tmp, "wb") as out:
            while True:
                chunk = r.read(1 << 20)
                if not chunk: break
                out.write(chunk); done += len(chunk)
        os.replace(tmp, local); os.utime(local, (f["mtime"], f["mtime"]))
        print("  %s  (%.0f%%, %.1f MB/s)" % (f["path"], 100.0 * done / max(total, 1), done / 1e6 / max(time.time() - t0, 0.1)))
    with get("/api/health/samples", format="csv") as r, open(os.path.join(DEST, "health_samples.csv"), "wb") as out:
        out.write(r.read())
    print("health_samples.csv updated; done.")


if __name__ == "__main__":
    main()
