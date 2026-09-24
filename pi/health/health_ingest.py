#!/usr/bin/env python3
"""health-ingest - wearable health data from the phone (Health Link app), kept on deckhub as ground truth for the WiFi CSI.

The Health Link app reads Health Connect (which Samsung Health and most wearables write into) and posts batches here. Every sample
keeps its own timestamp (UTC milliseconds) and where it came from, so it can be lined up with the CSI frames (t_host, also UTC) by
pi/health/csi_dataset.py. Stored in SQLite on the SSD: ~/health/health.db.

  POST /api/health/ingest        {"phone": "...", "items": [...]}  (JSON, optionally gzip)       -> {"stored": n, "deleted": m}
  GET  /api/health/summary       per type: count, first, last, latest value
  GET  /api/health/samples       ?type=heart_rate&from=<ms>&to=<ms>&format=json|csv
  GET  /api/dataset/list         files the laptop can pull (CSI captures + the aligned dataset), with size and mtime
  GET  /api/dataset/file         ?path=<relative path from /api/dataset/list>

Items (one per sample; interval types have start/end instead of t):
  {"type": "heart_rate", "id": "<record id>", "t": 1790200000000, "v": 72, "src": "com.sec.android.app.shealth", "dev": "Samsung SM-R960"}
  {"type": "sleep_stage", "id": "...", "start": ..., "end": ..., "v": 5, "x": {"stage": "deep"}}
  {"type": "deleted", "id": "<record id>"}           (a record removed in Health Connect)

Everything needs the deck token (X-Deck-Token header). Listens on the Tailscale address and localhost only: health data never
crosses the shared WiFi in the clear (the phone reaches it over Tailscale, which is encrypted).
  journalctl -u health-ingest -f
"""
import csv, gzip, hmac, http.server, io, json, os, socketserver, sqlite3, threading, time, urllib.parse

DB = os.path.expanduser(os.environ.get("HEALTH_DB", "~/health/health.db"))
PORT = int(os.environ.get("HEALTH_PORT", "8002"))
BIND = os.environ.get("HEALTH_BIND", "100.100.233.56 127.0.0.1").split()
TOKEN_FILE = os.path.expanduser(os.environ.get("HEALTH_TOKEN_FILE", "~/.config/health-ingest/token"))
DATA_DIRS = {"captures": os.path.expanduser("~/csi/captures"), "dataset": os.path.expanduser("~/datasets/csi_health"),
             "camera_labels": os.path.expanduser("~/datasets/camera_labels"),
             "camera_rec": os.path.expanduser("~/camera/rec")}         # the SkyViper's 5-min .ts recordings (for camera vitals)
MAX_BODY = 32 * 1024 * 1024

lock = threading.Lock()


def log(msg): print(msg, flush=True)


def token():
    with open(TOKEN_FILE) as f: return f.read().strip()


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS samples (
        type TEXT NOT NULL, rid TEXT NOT NULL, t_start INTEGER NOT NULL, t_end INTEGER, value REAL, extra TEXT,
        src TEXT, dev TEXT, phone TEXT, received INTEGER, PRIMARY KEY (type, rid, t_start))""")
    c.execute("CREATE INDEX IF NOT EXISTS samples_t ON samples (type, t_start)")
    c.execute("CREATE INDEX IF NOT EXISTS samples_rid ON samples (rid)")
    return c


conn = db()


def ingest(body, phone_hint):
    items = body.get("items") or []
    phone = str(body.get("phone") or phone_hint)[:64]
    now = int(time.time() * 1000)
    stored = deleted = 0
    with lock:
        for it in items:
            typ = str(it.get("type") or "")
            rid = str(it.get("id") or "")
            if not typ or not rid: continue
            if typ == "deleted":
                deleted += conn.execute("DELETE FROM samples WHERE rid = ?", (rid,)).rowcount; continue
            t0 = it.get("t", it.get("start"))
            if t0 is None: continue
            t1 = it.get("end", t0)
            v = it.get("v")
            conn.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (typ, rid, int(t0), int(t1), float(v) if v is not None else None,
                          json.dumps(it["x"]) if it.get("x") else None, str(it.get("src") or "")[:80],
                          str(it.get("dev") or "")[:80], phone, now))
            stored += 1
        conn.commit()
    return stored, deleted


# Reads take the same lock as writes: the one connection is shared by the server's threads, and two reads at once on it gave
# "sqlite3.InterfaceError: bad parameter or other API misuse" (the dashboards and the feeds poll constantly).
def summary():
    with lock:
        rows = conn.execute("""SELECT type, COUNT(*), MIN(t_start), MAX(t_start) FROM samples GROUP BY type ORDER BY type""").fetchall()
        out = {}
        for typ, n, t0, t1 in rows:
            last = conn.execute("SELECT value, src, dev FROM samples WHERE type=? ORDER BY t_start DESC LIMIT 1", (typ,)).fetchone()
            out[typ] = {"count": n, "first": t0, "last": t1, "latest": last[0], "src": last[1], "dev": last[2]}
    return out


def samples(q):
    typ = q.get("type", [None])[0]
    t0 = int(float(q.get("from", ["0"])[0])); t1 = int(float(q.get("to", [str(2**62)])[0]))
    sql = "SELECT type, rid, t_start, t_end, value, extra, src, dev FROM samples WHERE t_start >= ? AND t_start <= ?"
    args = [t0, t1]
    if typ: sql += " AND type = ?"; args.append(typ)
    with lock: return conn.execute(sql + " ORDER BY t_start", args).fetchall()


def dataset_files():
    out = []
    for key, d in DATA_DIRS.items():
        for root, _, files in os.walk(d):
            for f in files:
                p = os.path.join(root, f); st = os.stat(p)
                out.append({"path": key + "/" + os.path.relpath(p, d).replace(os.sep, "/"), "size": st.st_size, "mtime": int(st.st_mtime)})
    return sorted(out, key=lambda x: x["path"])


def resolve_file(rel):
    key, _, sub = rel.partition("/")
    base = DATA_DIRS.get(key)
    if not base or not sub: return None
    p = os.path.realpath(os.path.join(base, sub))
    return p if p.startswith(os.path.realpath(base) + os.sep) and os.path.isfile(p) else None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, (bytes, bytearray)): body = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _authorized(self):
        got = self.headers.get("X-Deck-Token", "")
        try: ok = bool(got) and hmac.compare_digest(got.encode(), token().encode())
        except OSError: ok = False
        if not ok:
            log("refused %s %s from %s: deck token %s" % (self.command, self.path.split("?")[0], self.client_address[0], "wrong" if got else "missing"))
            self._send(401, {"error": "deck token missing or wrong"})
        return ok

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/api/health/ingest": return self._send(404, {"error": "not found"})
        if not self._authorized(): return
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BODY: return self._send(413, {"error": "empty or too large"})
        raw = self.rfile.read(n)
        try:
            if self.headers.get("Content-Encoding") == "gzip": raw = gzip.decompress(raw)
            body = json.loads(raw)
        except Exception as e:
            return self._send(400, {"error": "bad body: %s" % e})
        stored, deleted = ingest(body, self.client_address[0])
        log("%s: %d stored, %d deleted (%d items)" % (body.get("phone") or self.client_address[0], stored, deleted, len(body.get("items") or [])))
        self._send(200, {"stored": stored, "deleted": deleted})

    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path == "/api/health/ping": return self._send(200, {"ok": True})
        if not self._authorized(): return
        if u.path == "/api/health/summary": return self._send(200, summary())
        if u.path == "/api/health/samples":
            rows = samples(q)
            if q.get("format", ["json"])[0] == "csv":
                b = io.StringIO(); w = csv.writer(b); w.writerow(["type", "id", "t_start_ms", "t_end_ms", "value", "extra", "src", "dev"])
                w.writerows(rows); return self._send(200, b.getvalue().encode(), "text/csv")
            keys = ["type", "id", "t_start", "t_end", "value", "extra", "src", "dev"]
            return self._send(200, [dict(zip(keys, r)) for r in rows])
        if u.path == "/api/dataset/list": return self._send(200, dataset_files())
        if u.path == "/api/dataset/file":
            p = resolve_file(q.get("path", [""])[0])
            if not p: return self._send(404, {"error": "no such file"})
            self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.path.getsize(p))); self.end_headers()
            with open(p, "rb") as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk: break
                    self.wfile.write(chunk)
            return
        self._send(404, {"error": "not found"})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True; allow_reuse_address = True


def serve(addr):
    while True:
        try: Server((addr, PORT), Handler).serve_forever()
        except OSError as e: log("web on %s:%d not available yet (%s)" % (addr, PORT, e)); time.sleep(15)


if __name__ == "__main__":
    if not os.path.exists(TOKEN_FILE): raise SystemExit("no token: put the deck token in %s (chmod 600)" % TOKEN_FILE)
    log("health-ingest: %s, port %d on %s" % (DB, PORT, ", ".join(BIND)))
    for a in BIND[1:]: threading.Thread(target=serve, args=(a,), daemon=True).start()
    serve(BIND[0])
