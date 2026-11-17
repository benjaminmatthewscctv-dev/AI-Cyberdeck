"""mapdata.py - everything the offline map downloads, once, while there is internet.

  regions    Geofabrik's region list (index-v1.json): a name like "texas", "us", "germany" or "north-america/us/illinois"
             gives both the OpenStreetMap extract (.osm.pbf, the addresses / places / streets) and the outline the map
             tiles are cut to.
  tiles      a vector-tile map of the region (streets, buildings, house numbers, water, land use, labels) cut from the
             newest Protomaps daily planet build with the pmtiles tool (fetched for this OS if it is not on PATH).
  assets     MapLibre GL, the PMTiles reader and the Protomaps style (npm), plus label fonts and map icons.

Downloads resume where they stopped; nothing here is needed again once the data directory is filled.
"""
import io, json, os, platform, shutil, stat, subprocess, sys, tarfile, time, urllib.parse, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "offline-map-setup/1.0"}
GEOFABRIK_INDEX = "https://download.geofabrik.de/index-v1.json"
PLANET_PBF = "https://planet.openstreetmap.org/pbf/planet-latest.osm.pbf"
PROTOMAPS_BUILDS = "https://build-metadata.protomaps.dev/builds.json"
PROTOMAPS_BUILD = "https://build.protomaps.com/%s"
PMTILES_RELEASE = "https://api.github.com/repos/protomaps/go-pmtiles/releases/latest"
PMTILES_FALLBACK_VERSION = "1.28.0"

# pinned web libraries (npm tarball, file inside it, where it goes under web/vendor)
NPM = [
    ("maplibre-gl", "5.24.0", [("package/dist/maplibre-gl.js", "maplibre-gl.js"), ("package/dist/maplibre-gl.css", "maplibre-gl.css")]),
    ("pmtiles", "4.5.0", [("package/dist/pmtiles.js", "pmtiles.js")]),
    ("@protomaps/basemaps", "5.7.2", [("package/dist/basemaps.js", "basemaps.js")]),
]
FONTS = ["Noto Sans Regular", "Noto Sans Medium", "Noto Sans Italic"]
FLAVORS = ["dark", "light", "grayscale", "white", "black"]
ASSET_MIRRORS = ["https://protomaps.github.io/basemaps-assets/", "https://raw.githubusercontent.com/protomaps/basemaps-assets/main/"]


def log(*a):
    print(*a, flush=True)


def _open(url, timeout=60, headers=None):
    return urllib.request.urlopen(urllib.request.Request(url, headers=dict(UA, **(headers or {}))), timeout=timeout)


def fetch_json(url, timeout=60):
    with _open(url, timeout) as r: return json.loads(r.read())


def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB": return ("%.1f %s" % (n, u)) if u != "B" else "%d B" % n
        n /= 1024.0


def download(url, dest, quiet=False, tries=8):
    """url -> dest, resuming a partial download (dest + '.part') and retrying dropped connections"""
    if os.path.exists(dest): return dest
    part = dest + ".part"; os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    for attempt in range(tries):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        try:
            hdr = {"Range": "bytes=%d-" % have} if have else {}
            with _open(url, 120, hdr) as r:
                if have and r.status != 206: have = 0                       # server ignored the range: start over
                total = r.headers.get("Content-Length"); total = int(total) + have if total else None
                with open(part, "ab" if have else "wb") as f:
                    got = have; t_last = 0
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk: break
                        f.write(chunk); got += len(chunk)
                        if not quiet and time.time() - t_last > 2:
                            t_last = time.time()
                            sys.stdout.write("\r  %s%s   " % (human(got), " / " + human(total) if total else "")); sys.stdout.flush()
            if total and os.path.getsize(part) < total: raise IOError("connection closed early")
            if not quiet: sys.stdout.write("\r  %s done%s\n" % (human(os.path.getsize(part)), " " * 20))
            os.replace(part, dest); return dest
        except Exception as e:
            if attempt == tries - 1 or getattr(e, "code", None) in (401, 403, 404, 410): raise
            if not quiet: log("\n  download interrupted (%s), retrying..." % str(e)[:80])
            time.sleep(min(60, 3 * (attempt + 1)))


# ---------------------------------------------------------------- regions
def geofabrik_index(cache_dir):
    path = os.path.join(cache_dir, "geofabrik-index.json")
    if not os.path.exists(path) or time.time() - os.path.getmtime(path) > 7 * 86400:
        log("Fetching the Geofabrik region list ...")
        download(GEOFABRIK_INDEX, path + ".new", quiet=True); os.replace(path + ".new", path)
    with open(path, encoding="utf-8") as f: return json.load(f)["features"]


def _region_path(p):
    url = (p.get("urls") or {}).get("pbf", "")
    return url.replace("https://download.geofabrik.de/", "").replace("-latest.osm.pbf", "")


def find_region(cache_dir, name):
    """a region by id, name or path ('texas', 'Texas', 'north-america/us/texas'); 'planet' for the whole world"""
    if name.lower() in ("planet", "world"):
        return {"id": "planet", "name": "Planet", "pbf": PLANET_PBF, "geometry": None, "bbox": [-180, -85, 180, 85], "iso": []}
    feats = geofabrik_index(cache_dir); n = name.strip().lower().strip("/")
    hits = [f for f in feats if f["properties"]["id"].lower() == n or _region_path(f["properties"]).lower() == n]
    if not hits: hits = [f for f in feats if f["properties"].get("name", "").lower() == n]
    if not hits:
        near = [f["properties"]["id"] for f in feats if n in f["properties"]["id"].lower() or n in f["properties"].get("name", "").lower()]
        raise SystemExit("No region called %r. Close matches: %s\n(list them with: python offline_map.py regions %s)"
                         % (name, ", ".join(near[:15]) or "none", name))
    f = hits[0]; p = f["properties"]
    return {"id": p["id"], "name": p.get("name", p["id"]), "pbf": p["urls"]["pbf"], "geometry": f.get("geometry"),
            "bbox": bbox_of(f.get("geometry")), "iso": p.get("iso3166-2") or p.get("iso3166-1:alpha2") or []}


def list_regions(cache_dir, needle=""):
    out = []
    for f in geofabrik_index(cache_dir):
        p = f["properties"]
        if needle.lower() in (p["id"] + " " + p.get("name", "") + " " + _region_path(p)).lower():
            out.append((_region_path(p), p.get("name", p["id"])))
    return sorted(out)


def bbox_of(geom):
    if not geom: return None
    xs, ys = [], []
    def walk(c):
        if isinstance(c[0], (int, float)): xs.append(c[0]); ys.append(c[1])
        else:
            for x in c: walk(x)
    walk(geom["coordinates"])
    return [min(xs), min(ys), max(xs), max(ys)]


def default_state(region):
    """'US-TX' -> 'TX' so addresses in a US state extract that lack addr:state still say it"""
    iso = region.get("iso") or []
    if isinstance(iso, str): iso = [iso]
    for c in iso:
        if isinstance(c, str) and c.startswith("US-") and len(c) == 5: return c[3:]
    return ""


# ---------------------------------------------------------------- the pmtiles tool
def pmtiles_tool(tools_dir):
    exe = "pmtiles.exe" if os.name == "nt" else "pmtiles"
    local = os.path.join(tools_dir, exe)
    if os.path.exists(local): return local
    if shutil.which("pmtiles"): return shutil.which("pmtiles")
    osname = {"Windows": "Windows", "Linux": "Linux", "Darwin": "Darwin"}.get(platform.system())
    m = platform.machine().lower()
    arch = "x86_64" if m in ("x86_64", "amd64") else "arm64" if m in ("aarch64", "arm64") else None
    if not osname or not arch: raise SystemExit("Get the pmtiles tool for this computer from github.com/protomaps/go-pmtiles/releases and put it on PATH")
    ext = "zip" if osname in ("Windows", "Darwin") else "tar.gz"
    url = None
    try:
        rel = fetch_json(PMTILES_RELEASE)
        for a in rel.get("assets", []):
            nm = a["name"]
            if osname in nm and nm.endswith(arch + "." + ext): url = a["browser_download_url"]; break
    except Exception as e:
        log("  (GitHub API unavailable: %s - using pmtiles %s)" % (str(e)[:60], PMTILES_FALLBACK_VERSION))
    v = PMTILES_FALLBACK_VERSION
    urls = [url] if url else ["https://github.com/protomaps/go-pmtiles/releases/download/v%s/go-pmtiles%s%s_%s_%s.%s" % (v, sep, v, osname, arch, ext)
                              for sep in ("_", "-")]
    os.makedirs(tools_dir, exist_ok=True); blob = None
    for url in urls:
        log("Fetching the pmtiles tool: %s" % url)
        try:
            with _open(url, 120) as r: blob = r.read(); break
        except Exception as e: log("  %s" % str(e)[:80])
    if blob is None: raise SystemExit("Get the pmtiles tool from github.com/protomaps/go-pmtiles/releases and put it in %s or on PATH" % tools_dir)
    if ext == "zip":
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            name = next(n for n in z.namelist() if os.path.basename(n) == exe)
            with open(local, "wb") as f: f.write(z.read(name))
    else:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
            m = next(m for m in t.getmembers() if os.path.basename(m.name) == exe and m.isfile())
            with open(local, "wb") as f: f.write(t.extractfile(m).read())
    os.chmod(local, os.stat(local).st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return local


def latest_build():
    """the newest Protomaps daily planet build, e.g. '20261116.pmtiles'"""
    try:
        builds = fetch_json(PROTOMAPS_BUILDS)
        keys = sorted(b["key"] for b in builds if str(b.get("key", "")).endswith(".pmtiles"))
        if keys: return keys[-1]
    except Exception as e:
        log("  (build list unavailable: %s - probing recent dates)" % str(e)[:60])
    for back in range(0, 21):
        key = time.strftime("%Y%m%d", time.gmtime(time.time() - back * 86400)) + ".pmtiles"
        try:
            req = urllib.request.Request(PROTOMAPS_BUILD % key, headers=dict(UA, Range="bytes=0-15"))
            with urllib.request.urlopen(req, timeout=20) as r:
                if r.status in (200, 206): return key
        except Exception: pass
    raise SystemExit("Could not find a Protomaps planet build at build.protomaps.com")


def get_tiles(data_dir, region, maxzoom=15, threads=4, source=None):
    """cut the region's map tiles out of the planet build into data/map.pmtiles"""
    out = os.path.join(data_dir, "map.pmtiles")
    tool = pmtiles_tool(os.path.join(data_dir, "tools"))
    src = source or PROTOMAPS_BUILD % latest_build()
    tmp = out + ".new"
    if os.path.exists(tmp): os.remove(tmp)
    cmd = [tool, "extract", src, tmp, "--maxzoom=%d" % maxzoom, "--download-threads=%d" % threads]
    if region.get("geometry"):
        rpath = os.path.join(data_dir, "region.geojson")
        with open(rpath, "w", encoding="utf-8") as f: json.dump({"type": "Feature", "properties": {}, "geometry": region["geometry"]}, f)
        cmd.append("--region=" + rpath)
    elif region.get("bbox") and region["id"] != "planet":
        cmd.append("--bbox=" + ",".join("%.6f" % v for v in region["bbox"]))
    log("Cutting map tiles for %s (zoom 0-%d) from %s" % (region["name"], maxzoom, src))
    log("  " + " ".join('"%s"' % c if " " in c else c for c in cmd))
    subprocess.run(cmd, check=True)
    os.replace(tmp, out)
    log("  map tiles: %s (%s)" % (out, human(os.path.getsize(out))))
    return out


# ---------------------------------------------------------------- web assets (all served locally afterwards)
def get_assets(web_dir, force=False):
    vendor = os.path.join(web_dir, "vendor"); os.makedirs(vendor, exist_ok=True)
    for pkg, ver, files in NPM:
        if not force and all(os.path.exists(os.path.join(vendor, dst)) for _, dst in files): continue
        url = "https://registry.npmjs.org/%s/-/%s-%s.tgz" % (pkg, pkg.split("/")[-1], ver)
        log("Fetching %s %s" % (pkg, ver))
        with _open(url, 120) as r: blob = r.read()
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
            for src, dst in files:
                with open(os.path.join(vendor, dst), "wb") as f: f.write(t.extractfile(src).read())
    jobs = []
    for fl in FLAVORS:
        for suffix in (".json", ".png", "@2x.json", "@2x.png"):
            jobs.append(("sprites/v4/%s%s" % (fl, suffix)))
    for font in FONTS:
        for start in range(0, 65536, 256):
            jobs.append("fonts/%s/%d-%d.pbf" % (font, start, start + 255))
    todo = [j for j in jobs if force or not os.path.exists(os.path.join(web_dir, "assets", j))]
    if not todo: return
    log("Fetching %d font and icon files ..." % len(todo))
    missing = []; dead = {}

    def one(rel):
        dest = os.path.join(web_dir, "assets", rel)
        for m in ASSET_MIRRORS:
            if dead.get(m, 0) >= 5: continue                              # a mirror that can't be reached at all: stop trying it
            try:
                download(m + urllib.parse.quote(rel), dest, quiet=True, tries=2); return
            except Exception as e:
                if getattr(e, "code", None) is None: dead[m] = dead.get(m, 0) + 1
        missing.append(rel)

    with ThreadPoolExecutor(8) as ex: list(ex.map(one, todo))
    if missing: log("  %d files could not be fetched (labels in some scripts may not show): %s ..." % (len(missing), missing[0]))
