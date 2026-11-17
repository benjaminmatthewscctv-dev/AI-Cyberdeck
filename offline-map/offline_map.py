#!/usr/bin/env python3
"""offline_map.py - a full offline map with address, place and waypoint search, served to a browser on this computer.

  python offline_map.py setup --region texas      download everything once (map tiles, addresses, fonts) - needs internet
  python offline_map.py serve --open              the map at http://127.0.0.1:8150 - works with no internet at all

  python offline_map.py regions illinois          find a region's name (any Geofabrik region, or "planet")
  python offline_map.py tiles --region texas      only the map tiles      (--maxzoom 15 = every street and house number)
  python offline_map.py addresses --region texas  only the address search (or --pbf my-extract.osm.pbf)
  python offline_map.py openaddresses FILE        add an OpenAddresses download (.geojson / .geojsonl / .csv, .gz ok)
  python offline_map.py search "123 main st"      search from the command line
  python offline_map.py gpx-import FILE.gpx       add waypoints from a GPX file   (gpx-export FILE.gpx writes them out)

Data lives in ./data next to this script, or wherever --data / OFFLINE_MAP_DATA points (it can be big: pick a roomy drive).
"""
import argparse, json, mimetypes, os, re, sys, threading, time, urllib.parse, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import geoindex  # noqa: E402

WEB = os.path.join(HERE, "web")
mimetypes.add_type("application/x-protobuf", ".pbf"); mimetypes.add_type("application/octet-stream", ".pmtiles")
mimetypes.add_type("text/javascript", ".js"); mimetypes.add_type("text/css", ".css")


def data_dir(args):
    return os.path.abspath(args.data or os.environ.get("OFFLINE_MAP_DATA") or os.path.join(HERE, "data"))


def read_region(dd):
    try:
        with open(os.path.join(dd, "region.json"), encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError): return {}


def write_region(dd, region):
    os.makedirs(dd, exist_ok=True)
    keep = {k: region.get(k) for k in ("id", "name", "bbox", "pbf")}
    keep["installed"] = time.strftime("%Y-%m-%d %H:%M")
    with open(os.path.join(dd, "region.json"), "w", encoding="utf-8") as f: json.dump(keep, f, indent=1)


# ---------------------------------------------------------------- the web server
class Handler(BaseHTTPRequestHandler):
    server_version = "OfflineMap/1.0"
    index = None; dd = None; quiet = False

    def log_message(self, fmt, *a):
        if not self.quiet: sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % a))

    # ---- helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)

    def _err(self, code, msg):
        self._json({"error": msg}, code)

    def _body(self, limit=20 * 1024 * 1024):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit: raise ValueError("too large")
        return self.rfile.read(n) if n else b""

    def _file(self, path, cache="public, max-age=86400"):
        try:
            size = os.path.getsize(path); f = open(path, "rb")
        except OSError:
            return self._err(404, "not found")
        with f:
            start, end = 0, size - 1; rng = self.headers.get("Range"); code = 200
            if rng:
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
                if not m or (m.group(1) == "" and m.group(2) == ""):
                    self.send_response(416); self.send_header("Content-Range", "bytes */%d" % size); self.end_headers(); return
                if m.group(1) == "": start = max(0, size - int(m.group(2)))
                else:
                    start = int(m.group(1)); end = min(size - 1, int(m.group(2))) if m.group(2) else size - 1
                if start >= size or start > end:
                    self.send_response(416); self.send_header("Content-Range", "bytes */%d" % size); self.end_headers(); return
                code = 206
            length = end - start + 1
            self.send_response(code)
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(length)); self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", cache)
            st = os.stat(path); self.send_header("ETag", '"%x-%x"' % (int(st.st_mtime), st.st_size))
            if code == 206: self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if self.command == "HEAD": return
            f.seek(start); left = length
            try:
                while left > 0:
                    chunk = f.read(min(left, 1 << 18))
                    if not chunk: break
                    self.wfile.write(chunk); left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _static(self, root, rel):
        full = os.path.realpath(os.path.join(root, urllib.parse.unquote(rel)))
        if not full.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(full): return self._err(404, "not found")
        return self._file(full, "no-cache" if full.endswith((".html", "app.js", "app.css")) else "public, max-age=604800")

    # ---- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path); p = u.path; q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if p in ("/", "/index.html"): return self._static(WEB, "index.html")
            if p == "/tiles/map.pmtiles": return self._file(os.path.join(self.dd, "map.pmtiles"), "no-cache")
            if p.startswith("/api/"): return self._api_get(p[5:], q)
            return self._static(WEB, p.lstrip("/"))
        except Exception as e:
            return self._err(500, str(e)[:200])

    def _api_get(self, ep, q):
        ix = self.index
        if ep == "info":
            reg = read_region(self.dd); tiles = os.path.join(self.dd, "map.pmtiles")
            return self._json({"region": reg, "tiles": os.path.exists(tiles), "tiles_bytes": os.path.getsize(tiles) if os.path.exists(tiles) else 0,
                               "assets": os.path.exists(os.path.join(WEB, "vendor", "maplibre-gl.js")), "stats": ix.stats()})
        if ep == "search":
            lat, lon = _f(q.get("lat")), _f(q.get("lon"))
            return self._json({"results": ix.search(q.get("q", ""), lat, lon, int(_f(q.get("limit")) or 20))})
        if ep == "reverse":
            lat, lon = _f(q.get("lat")), _f(q.get("lon"))
            if lat is None or lon is None: return self._err(400, "lat and lon")
            return self._json({"result": ix.reverse(lat, lon)})
        if ep == "waypoints":
            return self._json({"waypoints": ix.waypoints()})
        if ep == "waypoints.gpx":
            body = ix.export_gpx().encode()
            self.send_response(200); self.send_header("Content-Type", "application/gpx+xml")
            self.send_header("Content-Disposition", 'attachment; filename="waypoints-%s.gpx"' % time.strftime("%Y%m%d"))
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        return self._err(404, "no such endpoint")

    def _write_allowed(self):
        if self.server.allow_remote_edits: return True
        host = self.client_address[0]
        return host in ("127.0.0.1", "::1") or host.startswith("::ffff:127.")

    def do_POST(self):
        p = urllib.parse.urlsplit(self.path).path
        if not self._write_allowed(): return self._err(403, "waypoints can only be changed on this computer (start with --allow-remote-edits)")
        try:
            if p == "/api/waypoints":
                d = json.loads(self._body() or b"{}")
                return self._json({"waypoint": self.index.add_waypoint(d.get("name"), d.get("lat"), d.get("lon"), d.get("notes", ""), d.get("color", ""))}, 201)
            if p == "/api/waypoints/import":
                return self._json({"added": self.index.import_gpx(self._body())})
            return self._err(404, "no such endpoint")
        except (ValueError, TypeError, KeyError) as e:
            return self._err(400, str(e)[:200])
        except Exception as e:
            return self._err(500, str(e)[:200])

    def do_PUT(self):
        m = re.fullmatch(r"/api/waypoints/(\d+)", urllib.parse.urlsplit(self.path).path)
        if not m: return self._err(404, "no such endpoint")
        if not self._write_allowed(): return self._err(403, "waypoints can only be changed on this computer (start with --allow-remote-edits)")
        try:
            w = self.index.update_waypoint(int(m.group(1)), json.loads(self._body() or b"{}"))
            return self._json({"waypoint": w}) if w else self._err(404, "no such waypoint")
        except (ValueError, TypeError) as e:
            return self._err(400, str(e)[:200])

    def do_DELETE(self):
        m = re.fullmatch(r"/api/waypoints/(\d+)", urllib.parse.urlsplit(self.path).path)
        if not m: return self._err(404, "no such endpoint")
        if not self._write_allowed(): return self._err(403, "waypoints can only be changed on this computer (start with --allow-remote-edits)")
        return self._json({"deleted": self.index.delete_waypoint(int(m.group(1)))})


def _f(v):
    try: return float(v)
    except (TypeError, ValueError): return None


def serve(dd, host="127.0.0.1", port=8150, open_browser=False, allow_remote_edits=False, quiet=False):
    Handler.index = geoindex.Index(dd); Handler.dd = dd; Handler.quiet = quiet
    srv = ThreadingHTTPServer((host, port), Handler); srv.daemon_threads = True; srv.allow_remote_edits = allow_remote_edits
    url = "http://%s:%d/" % ("127.0.0.1" if host in ("0.0.0.0", "::") else host, port)
    st = Handler.index.stats()
    print("Offline map: %s   (data: %s)" % (url, dd))
    print("  %d addresses, %d places, %d points of interest, %d streets, %d waypoints; map tiles %s"
          % (st["addresses"], st["places"], st["pois"], st["streets"], st["waypoints"],
             "ready" if os.path.exists(os.path.join(dd, "map.pmtiles")) else "MISSING - run setup"))
    if not os.path.exists(os.path.join(WEB, "vendor", "maplibre-gl.js")): print("  map library missing - run:  python offline_map.py assets")
    if open_browser: threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try: srv.serve_forever()
    except KeyboardInterrupt: pass


# ---------------------------------------------------------------- command line
def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline map with address and waypoint search", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--data", help="data directory (default ./data next to this script, or OFFLINE_MAP_DATA)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="download map tiles, addresses and web assets for a region (needs internet)")
    s.add_argument("--region", required=True, help='Geofabrik region ("texas", "us", "germany", "north-america/us/illinois") or "planet"')
    s.add_argument("--maxzoom", type=int, default=15, help="most detailed zoom to keep (15 = full detail, every house number; 12 = much smaller)")
    s.add_argument("--skip-tiles", action="store_true"); s.add_argument("--skip-addresses", action="store_true")
    s.add_argument("--keep-pbf", action="store_true", help="keep the downloaded .osm.pbf after indexing")
    s.add_argument("--node-index", default="flex_mem", help="pyosmium location index (dense_file_array,FILE for the planet)")

    s = sub.add_parser("tiles", help="download / refresh only the map tiles")
    s.add_argument("--region", help="region (default: the installed one)"); s.add_argument("--bbox", help="minlon,minlat,maxlon,maxlat instead of a region")
    s.add_argument("--maxzoom", type=int, default=15); s.add_argument("--source", help="a planet .pmtiles URL or file (default: newest Protomaps build)")

    s = sub.add_parser("addresses", help="download / refresh only the address search")
    s.add_argument("--region", help="region (default: the installed one)"); s.add_argument("--pbf", help="index this .osm.pbf / .osm file instead of downloading")
    s.add_argument("--keep-pbf", action="store_true"); s.add_argument("--node-index", default="flex_mem"); s.add_argument("--state", default=None, help="state for addresses that lack one")

    s = sub.add_parser("openaddresses", help="add an OpenAddresses file to the search"); s.add_argument("file"); s.add_argument("--state", default="")
    sub.add_parser("assets", help="download the map library, fonts and icons")
    s = sub.add_parser("regions", help="list Geofabrik regions"); s.add_argument("match", nargs="?", default="")

    s = sub.add_parser("serve", help="run the map (no internet needed)")
    s.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to share it on your network / Tailscale")
    s.add_argument("--port", type=int, default=8150); s.add_argument("--open", action="store_true", help="open it in the browser")
    s.add_argument("--allow-remote-edits", action="store_true", help="let other computers add / change waypoints")

    s = sub.add_parser("search", help="search addresses, places and waypoints"); s.add_argument("query", nargs="+")
    s.add_argument("--near", help="lat,lon to rank nearby results first"); s.add_argument("--limit", type=int, default=10)
    s = sub.add_parser("gpx-import", help="add waypoints from a GPX file"); s.add_argument("file")
    s = sub.add_parser("gpx-export", help="write all waypoints to a GPX file"); s.add_argument("file")

    a = ap.parse_args(argv); dd = data_dir(a); os.makedirs(dd, exist_ok=True)

    if a.cmd == "serve":
        return serve(dd, a.host, a.port, a.open, a.allow_remote_edits)
    if a.cmd == "search":
        near = geoindex.parse_coords(a.near) if a.near else None
        for r in geoindex.Index(dd).search(" ".join(a.query), near[0] if near else None, near[1] if near else None, a.limit):
            print("%-9s %-70s %10.6f %11.6f  %s" % (r["kind"], r["label"][:70], r["lat"], r["lon"], r.get("detail", "")))
        return
    if a.cmd == "gpx-import":
        with open(a.file, "rb") as f: print("added %d waypoints" % geoindex.Index(dd).import_gpx(f.read())); return
    if a.cmd == "gpx-export":
        with open(a.file, "w", encoding="utf-8") as f: f.write(geoindex.Index(dd).export_gpx())
        print("wrote", a.file); return
    if a.cmd == "openaddresses":
        print(geoindex.import_openaddresses(a.file, os.path.join(dd, "places.db"), a.state)); return

    import mapdata
    if a.cmd == "regions":
        for path, name in mapdata.list_regions(dd, a.match): print("%-55s %s" % (path, name))
        print("%-55s %s" % ("planet", "the whole world (~120 GB of tiles, ~80 GB extract)")); return
    if a.cmd == "assets":
        mapdata.get_assets(WEB); print("web assets ready"); return

    def region_for(name):
        if name: return mapdata.find_region(dd, name)
        reg = read_region(dd)
        if not reg.get("id"): raise SystemExit("Say which region: --region NAME   (see: python offline_map.py regions)")
        return mapdata.find_region(dd, reg["id"])

    if a.cmd == "tiles":
        if a.bbox:
            bb = [float(x) for x in a.bbox.split(",")]
            reg = {"id": "bbox", "name": "bbox " + a.bbox, "bbox": bb, "geometry": None}
        else:
            reg = region_for(a.region)
        mapdata.get_tiles(dd, reg, a.maxzoom, source=a.source)
        if not read_region(dd).get("id") or a.region or a.bbox: write_region(dd, reg)
        return
    if a.cmd == "addresses":
        if a.pbf:
            st = a.state if a.state is not None else ""
            print(geoindex.import_osm(a.pbf, os.path.join(dd, "places.db"), st, a.node_index)); return
        reg = region_for(a.region)
        return index_region(dd, reg, a.keep_pbf, a.node_index, a.state)
    if a.cmd == "setup":
        reg = mapdata.find_region(dd, a.region)
        print("Region: %s  (bounds %s)" % (reg["name"], ", ".join("%.3f" % v for v in reg["bbox"] or [])))
        write_region(dd, reg)
        mapdata.get_assets(WEB)
        if not a.skip_tiles: mapdata.get_tiles(dd, reg, a.maxzoom)
        if not a.skip_addresses: index_region(dd, reg, a.keep_pbf, a.node_index, None)
        print("\nDone. Start the map with:  python offline_map.py serve --open")


def index_region(dd, reg, keep_pbf, node_index, state):
    import mapdata
    pbf = os.path.join(dd, "downloads", os.path.basename(urllib.parse.urlsplit(reg["pbf"]).path))
    print("Downloading the OpenStreetMap extract for %s: %s" % (reg["name"], reg["pbf"]))
    mapdata.download(reg["pbf"], pbf)
    counts = geoindex.import_osm(pbf, os.path.join(dd, "places.db"), state if state is not None else mapdata.default_state(reg), node_index)
    print("  indexed: %s" % ", ".join("%d %s" % (v, k) for k, v in sorted(counts.items())))
    if not keep_pbf:
        try: os.remove(pbf)
        except OSError: pass


if __name__ == "__main__":
    main()
