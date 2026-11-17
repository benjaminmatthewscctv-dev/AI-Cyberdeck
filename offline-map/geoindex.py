"""geoindex.py - the offline address / place / waypoint search behind the offline map.

  places.db     every address, named place, point of interest and street from an OpenStreetMap extract (.osm.pbf or .osm),
                plus optional OpenAddresses files. A SQLite table with an FTS5 full-text index (prefix search, abbreviations
                expanded) and an R*Tree for "what is here" lookups. Rebuildable: re-run the import any time.
  waypoints.db  your own saved points (name, notes, colour). Never touched by an import; GPX import / export.

Only the standard library is needed to search. Importing an OSM extract needs pyosmium (pip install osmium).
"""
import gzip, json, math, os, re, sqlite3, threading, time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

# ---------------------------------------------------------------- text normalisation (same rules for the index and the query)
ABBREV = {
    "st": "street", "str": "street", "ave": "avenue", "av": "avenue", "rd": "road", "dr": "drive", "ln": "lane",
    "blvd": "boulevard", "ct": "court", "cir": "circle", "pl": "place", "pkwy": "parkway", "hwy": "highway",
    "fwy": "freeway", "expy": "expressway", "trl": "trail", "ter": "terrace", "sq": "square", "pt": "point",
    "mt": "mount", "ft": "fort", "hts": "heights", "cv": "cove", "xing": "crossing", "tpke": "turnpike", "rte": "route",
    "frwy": "freeway", "aly": "alley", "bnd": "bend", "brg": "bridge", "byp": "bypass", "ctr": "center", "cres": "crescent",
    "est": "estate", "ext": "extension", "grv": "grove", "hl": "hill", "is": "island", "jct": "junction", "lk": "lake",
    "lp": "loop", "mdw": "meadow", "pk": "park", "plz": "plaza", "rdg": "ridge", "spg": "spring", "sta": "station",
    "vly": "valley", "vw": "view", "wy": "way", "co": "county", "cr": "county road", "fm": "farm to market",
    "n": "north", "s": "south", "e": "east", "w": "west", "ne": "northeast", "nw": "northwest", "se": "southeast",
    "sw": "southwest", "apt": "apartment", "ste": "suite",
}
US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana", "ME": "maine",
    "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota", "MS": "mississippi", "MO": "missouri",
    "MT": "montana", "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico",
    "NY": "new york", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon",
    "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee",
    "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia", "PR": "puerto rico",
}
STATE_BY_NAME = {v: k for k, v in US_STATES.items()}
_TOKEN = re.compile(r"[\w]+", re.UNICODE)


def tokens(text):
    """lower-case words with abbreviations expanded: 'N Main St.' -> ['north', 'main', 'street']"""
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower().replace("'", "")
    out = []
    for w in _TOKEN.findall(t):
        out.extend(ABBREV.get(w, w).split())
    return out


def norm(text):
    return " ".join(tokens(text))


def state_words(state):
    """index text for a state: 'TX' -> 'tx texas', 'Texas' -> 'texas tx' (so either spelling finds it)"""
    s = str(state or "").strip()
    if not s: return ""
    up = s.upper()
    if up in US_STATES: return "%s %s" % (up.lower(), US_STATES[up])
    ab = STATE_BY_NAME.get(s.lower())
    return "%s %s" % (s.lower(), ab.lower()) if ab else s


# ---------------------------------------------------------------- what counts as a place / point of interest in OSM
PLACE_TYPES = {"city": 6.0, "town": 5.0, "village": 4.0, "hamlet": 3.0, "suburb": 3.0, "borough": 3.0, "quarter": 2.5,
               "neighbourhood": 2.5, "locality": 1.5, "island": 2.5, "county": 3.5, "state": 5.0, "country": 6.0,
               "municipality": 4.5, "isolated_dwelling": 0.5, "farm": 0.5, "square": 1.0}
POI_KEYS = ("amenity", "shop", "tourism", "leisure", "historic", "office", "craft", "aeroway", "railway",
            "public_transport", "natural", "man_made", "healthcare", "emergency", "sport", "landuse", "military",
            "waterway", "building", "highway", "boundary", "club")
POI_SKIP = {("highway", "street_lamp"), ("natural", "tree"), ("building", "yes"), ("landuse", "residential")}
CITY_PLACES = {"city", "town", "village", "hamlet"}
KIND_BOOST = {"waypoint": 4.0, "place": 0.0, "poi": 1.0, "street": 0.8, "address": 0.6}

SCHEMA = """
CREATE TABLE IF NOT EXISTS features(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT, housenumber TEXT, street TEXT, unit TEXT, city TEXT, state TEXT,
  postcode TEXT, category TEXT, lat REAL NOT NULL, lon REAL NOT NULL, source TEXT, osm TEXT, search TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


def _connect(path, readonly=False):
    if readonly:
        con = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(path).replace("\\", "/"), uri=True, check_same_thread=False)
    else:
        con = sqlite3.connect(path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def has_fts5():
    try:
        c = sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE t USING fts5(a)"); c.close(); return True
    except sqlite3.OperationalError:
        return False


def label_of(r):
    """one-line display text for a features row (sqlite3.Row or dict)"""
    g = (lambda k: (r[k] if k in r.keys() else None) or "") if hasattr(r, "keys") else (lambda k: r.get(k) or "")
    city_line = ", ".join(x for x in (g("city"), " ".join(x for x in (g("state"), g("postcode")) if x)) if x)
    if g("kind") == "address":
        line = " ".join(x for x in (g("housenumber"), g("street")) if x)
        if g("unit"): line += " #" + g("unit")
        if g("name"): line = g("name") + ", " + line
        return ", ".join(x for x in (line, city_line) if x)
    parts = [g("name") or g("street")]
    if g("kind") == "address" or g("housenumber"): parts.append(" ".join(x for x in (g("housenumber"), g("street")) if x))
    parts.append(city_line)
    return ", ".join(x for x in parts if x)


# ---------------------------------------------------------------- building places.db
class Builder:
    """batched inserts into places.db; finish() fills missing cities and (re)builds the search indexes"""

    def __init__(self, db_path, source, default_state=""):
        self.con = _connect(db_path); self.con.executescript(SCHEMA)
        self.con.execute("PRAGMA journal_mode=WAL"); self.con.execute("PRAGMA synchronous=OFF")
        self.source = source; self.default_state = default_state; self.rows = []; self.count = {}
        self.con.execute("DELETE FROM features WHERE source=?", (source,)); self.con.commit()

    def add(self, kind, lat, lon, name="", housenumber="", street="", unit="", city="", state="", postcode="", category="", osm=""):
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180): return
        state = state or (self.default_state if kind == "address" else "")
        self.rows.append((kind, name or None, housenumber or None, street or None, unit or None, city or None, state or None,
                          postcode or None, category or None, round(lat, 7), round(lon, 7), self.source, osm or None))
        self.count[kind] = self.count.get(kind, 0) + 1
        if len(self.rows) >= 20000: self.flush()

    def flush(self):
        if not self.rows: return
        self.con.executemany("INSERT INTO features(kind,name,housenumber,street,unit,city,state,postcode,category,lat,lon,source,osm,search)"
                             " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'')", self.rows)
        self.con.commit(); self.rows = []

    def finish(self, log=print):
        self.flush()
        fill_cities(self.con, self.source, log)
        build_search_text(self.con, self.source, log)
        rebuild_indexes(self.con, log)
        self.con.execute("INSERT OR REPLACE INTO meta VALUES('updated', ?)", (time.strftime("%Y-%m-%d %H:%M"),))
        self.con.commit(); self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)"); self.con.close()
        return self.count


def fill_cities(con, source, log=print):
    """addresses without addr:city get the nearest city / town / village / hamlet (within ~30 km): how they'd be posted"""
    grid = {}
    for r in con.execute("SELECT name, lat, lon FROM features WHERE kind='place' AND category IN (%s) AND name IS NOT NULL"
                         % ",".join("'%s'" % c for c in CITY_PLACES)):
        grid.setdefault((int(math.floor(r[1] * 4)), int(math.floor(r[2] * 4))), []).append((r[1], r[2], r[0]))
    if not grid: return
    todo = con.execute("SELECT id, lat, lon FROM features WHERE source=? AND city IS NULL AND kind IN ('address','poi','street')", (source,)).fetchall()
    log("  naming the town for %d entries without one" % len(todo))
    upd = []
    for fid, lat, lon in todo:
        cy, cx = int(math.floor(lat * 4)), int(math.floor(lon * 4)); best = None; coslat = math.cos(math.radians(lat))
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for plat, plon, pname in grid.get((cy + dy, cx + dx), ()):
                    d = (plat - lat) ** 2 + ((plon - lon) * coslat) ** 2
                    if best is None or d < best[0]: best = (d, pname)
        if best and best[0] < 0.08: upd.append((best[1], fid))
        if len(upd) >= 50000: con.executemany("UPDATE features SET city=? WHERE id=?", upd); upd = []
    con.executemany("UPDATE features SET city=? WHERE id=?", upd); con.commit()


def build_search_text(con, source, log=print):
    log("  building search text")
    cur = con.execute("SELECT id, kind, name, housenumber, street, unit, city, state, postcode, category FROM features WHERE source=?", (source,))
    upd = []
    while True:
        batch = cur.fetchmany(20000)
        if not batch: break
        for r in batch:
            words = [r["name"], r["housenumber"], r["street"], r["unit"], r["city"], state_words(r["state"]), r["postcode"],
                     (r["category"] or "").replace("_", " ")]
            upd.append((norm(" ".join(w for w in words if w)), r["id"]))
        con.executemany("UPDATE features SET search=? WHERE id=?", upd); upd = []
    con.commit()


def rebuild_indexes(con, log=print):
    log("  building the search index")
    con.execute("DROP TABLE IF EXISTS features_fts"); con.execute("DROP TABLE IF EXISTS features_rtree")
    if has_fts5():
        con.execute("CREATE VIRTUAL TABLE features_fts USING fts5(search, content='features', content_rowid='id', "
                    "tokenize='unicode61 remove_diacritics 2', prefix='1 2 3')")
        con.execute("INSERT INTO features_fts(features_fts) VALUES('rebuild')")
    else:
        log("  (this Python's SQLite has no FTS5: searching falls back to a slower word scan)")
    con.execute("CREATE VIRTUAL TABLE features_rtree USING rtree(id, minlat, maxlat, minlon, maxlon)")
    con.execute("INSERT INTO features_rtree SELECT id, lat, lat, lon, lon FROM features")
    con.execute("CREATE INDEX IF NOT EXISTS features_source ON features(source)")
    con.commit()


# ---------------------------------------------------------------- importers
def import_osm(path, db_path, default_state="", node_index="flex_mem", log=print):
    """addresses, named places, points of interest and named streets from an .osm.pbf / .osm(.bz2/.gz) file"""
    try:
        import osmium
    except ImportError:
        raise SystemExit("Importing OpenStreetMap data needs pyosmium:  python -m pip install osmium")
    b = Builder(db_path, os.path.basename(path), default_state)
    seen_streets = set(); t0 = time.time(); n = [0]

    def poi_category(tags):
        if "place" in tags: return None
        for k in POI_KEYS:
            v = tags.get(k)
            if v and (k, v) not in POI_SKIP and v != "no": return "%s_%s" % (k, v) if k in ("building", "landuse", "natural") else v
        return None

    def addr(tags):
        return dict(housenumber=tags.get("addr:housenumber", ""), street=tags.get("addr:street") or tags.get("addr:place", ""),
                    unit=tags.get("addr:unit") or tags.get("addr:flats", ""), city=tags.get("addr:city", ""),
                    state=tags.get("addr:state", ""), postcode=tags.get("addr:postcode", ""))

    def take(tags, lat, lon, osm_id):
        name = tags.get("name") or tags.get("name:en") or ""
        place = tags.get("place")
        if name and place:
            b.add("place", lat, lon, name=name, category=place, state=tags.get("addr:state", ""), osm=osm_id)
            return
        a = addr(tags)
        cat = poi_category(tags)
        if name and cat:
            b.add("poi", lat, lon, name=name, category=cat, osm=osm_id, **a)
        elif a["housenumber"] and a["street"]:
            b.add("address", lat, lon, name=name if name else "", osm=osm_id, **a)

    class H(osmium.SimpleHandler):
        def node(self, o):
            n[0] += 1
            if n[0] % 5000000 == 0: log("  %dM nodes read (%ds)" % (n[0] // 1000000, time.time() - t0))
            if not o.tags: return
            t = o.tags
            if "name" in t or "addr:housenumber" in t:
                loc = o.location
                if loc.valid(): take({k.k: k.v for k in t}, loc.lat, loc.lon, "n%d" % o.id)

        def way(self, o):
            t = o.tags
            if not t: return
            hw = t.get("highway"); name = t.get("name")
            pts = None
            if hw and name and not t.get("addr:housenumber") and hw not in ("bus_stop", "platform", "elevator", "corridor"):
                pts = [(nd.lat, nd.lon) for nd in o.nodes if nd.location.valid()]
                if not pts: return
                mid = pts[len(pts) // 2]
                key = (name, round(mid[0], 1), round(mid[1], 1))          # one entry per street name per ~10 km cell
                if key in seen_streets: return
                seen_streets.add(key)
                b.add("street", mid[0], mid[1], name=name, street=name, category=hw, city=t.get("addr:city", ""), osm="w%d" % o.id)
                return
            if "name" in t or "addr:housenumber" in t:
                pts = [(nd.lat, nd.lon) for nd in o.nodes if nd.location.valid()]
                if not pts: return
                if len(pts) > 1 and pts[0] == pts[-1]: pts = pts[:-1]
                take({k.k: k.v for k in t}, sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts), "w%d" % o.id)

    log("Reading %s ..." % path)
    H().apply_file(path, locations=True, idx=node_index)
    log("  read in %ds" % (time.time() - t0))
    return b.finish(log)


def import_openaddresses(path, db_path, default_state="", log=print):
    """an OpenAddresses download: .geojson / .geojsonl (one feature per line), optionally .gz, or the classic .csv"""
    b = Builder(db_path, os.path.basename(path), default_state)
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
        if ".csv" in path.lower():
            import csv
            for row in csv.DictReader(f):
                row = {k.upper(): v for k, v in row.items() if k}
                try: lat, lon = float(row.get("LAT")), float(row.get("LON"))
                except (TypeError, ValueError): continue
                if row.get("NUMBER") and row.get("STREET"):
                    b.add("address", lat, lon, housenumber=row["NUMBER"], street=row["STREET"].title() if row["STREET"].isupper() else row["STREET"],
                          unit=row.get("UNIT", ""), city=(row.get("CITY") or "").title(), state=row.get("REGION", ""), postcode=row.get("POSTCODE", ""))
        else:
            first = f.read(1); f.seek(0)
            feats = json.load(f).get("features", []) if first == "{" and not _is_geojsonl(path) else (json.loads(l) for l in f if l.strip())
            for ft in feats:
                p = ft.get("properties") or {}; co = (ft.get("geometry") or {}).get("coordinates") or []
                if len(co) < 2 or not p.get("number") or not p.get("street"): continue
                st = p["street"]; city = p.get("city") or ""
                b.add("address", float(co[1]), float(co[0]), housenumber=p["number"], street=st.title() if st.isupper() else st,
                      unit=p.get("unit") or "", city=city.title() if city.isupper() else city, state=p.get("region") or "", postcode=p.get("postcode") or "")
    return b.finish(log)


def _is_geojsonl(path):
    p = path.lower()
    return p.endswith(".geojsonl") or p.endswith(".geojsonl.gz") or p.endswith(".ndjson")


# ---------------------------------------------------------------- searching
_COORD = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[, ]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def parse_coords(q):
    m = _COORD.match(q or "")
    if not m: return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.0 * math.asin(min(1.0, math.sqrt(a)))


class Index:
    """read side of places.db + waypoints.db, safe to share between server threads"""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.places_path = os.path.join(data_dir, "places.db"); self.wp_path = os.path.join(data_dir, "waypoints.db")
        self._local = threading.local(); self.wp_lock = threading.Lock()
        os.makedirs(data_dir, exist_ok=True)
        con = sqlite3.connect(self.wp_path)
        con.execute("CREATE TABLE IF NOT EXISTS waypoints(id INTEGER PRIMARY KEY, name TEXT NOT NULL, notes TEXT DEFAULT '', "
                    "lat REAL NOT NULL, lon REAL NOT NULL, color TEXT DEFAULT '#ff3b6b', created TEXT, updated TEXT)")
        con.commit(); con.close()

    # ---- connections (one per thread)
    def places(self):
        c = getattr(self._local, "places", None)
        if c is None and os.path.exists(self.places_path):
            c = self._local.places = _connect(self.places_path, readonly=True)
            try: c.execute("SELECT 1 FROM features_fts LIMIT 0"); self._local.fts = True
            except sqlite3.OperationalError: self._local.fts = False
        return c

    def wp(self):
        c = getattr(self._local, "wp", None)
        if c is None: c = self._local.wp = _connect(self.wp_path)
        return c

    def stats(self):
        out = {"addresses": 0, "places": 0, "pois": 0, "streets": 0, "waypoints": 0, "updated": None}
        c = self.places()
        if c is not None:
            try:
                for kind, n in c.execute("SELECT kind, count(*) FROM features GROUP BY kind"):
                    out[{"address": "addresses", "place": "places", "poi": "pois", "street": "streets"}.get(kind, kind)] = n
                r = c.execute("SELECT value FROM meta WHERE key='updated'").fetchone(); out["updated"] = r[0] if r else None
            except sqlite3.OperationalError: pass
        out["waypoints"] = self.wp().execute("SELECT count(*) FROM waypoints").fetchone()[0]
        return out

    # ---- search
    def search(self, q, lat=None, lon=None, limit=20):
        q = (q or "").strip()[:200]
        if not q: return []
        out = []
        co = parse_coords(q)
        if co:
            out.append({"kind": "coords", "label": "%.6f, %.6f" % co, "lat": co[0], "lon": co[1], "detail": "coordinates"})
            near = self.reverse(co[0], co[1])
            if near: near = dict(near); near["detail"] = "nearest: " + near["detail"]; out.append(near)
            return out
        qt = tokens(q)
        if not qt: return []
        center = (lat, lon) if lat is not None and lon is not None else None
        out.extend(self._search_waypoints(qt, center))
        out.extend(self._search_places(qt, center, limit))
        out.sort(key=lambda r: -r.pop("_score", 0))
        return out[:limit]

    def _search_waypoints(self, qt, center):
        res = []
        for r in self.wp().execute("SELECT * FROM waypoints"):
            hay = norm((r["name"] or "") + " " + (r["notes"] or "")).split()
            hit = sum(1 for t in qt if any(h.startswith(t) for h in hay))
            if hit < len(qt): continue
            d = self._wp_row(r); d["kind"] = "waypoint"; d["label"] = r["name"]; d["detail"] = "waypoint" + (" - " + r["notes"][:60] if r["notes"] else "")
            d["_score"] = 10 + KIND_BOOST["waypoint"] - (math.log1p(dist_km(center[0], center[1], r["lat"], r["lon"])) * 0.6 if center else 0)
            res.append(d)
        return res

    def _search_places(self, qt, center, limit):
        c = self.places()
        if c is None: return []
        rows = {}
        if getattr(self._local, "fts", False):
            phrase = lambda t, last: '"%s"%s' % (t.replace('"', ""), "*" if last or not t.isdigit() else "")
            terms = [phrase(t, i == len(qt) - 1) for i, t in enumerate(qt)]
            for expr, matched_all in ((" AND ".join(terms), True), (" OR ".join(terms), False)):
                if not matched_all and len(rows) >= limit: break
                if not matched_all and len(qt) < 2: break
                try:
                    cur = c.execute("SELECT f.*, bm25(features_fts) AS rank FROM features_fts JOIN features f ON f.id = features_fts.rowid "
                                    "WHERE features_fts MATCH ? ORDER BY rank LIMIT 400", (expr,))
                    for r in cur:
                        if r["id"] not in rows: rows[r["id"]] = (r, matched_all)
                except sqlite3.OperationalError:
                    continue
        else:                                                            # no FTS5: AND of LIKE terms on the search column
            sql = "SELECT *, 0 AS rank FROM features WHERE " + " AND ".join(["(' ' || search) LIKE ?"] * len(qt)) + " LIMIT 400"
            for r in c.execute(sql, ["% " + t + "%" for t in qt]): rows[r["id"]] = (r, True)
        res = []
        for r, all_matched in rows.values():
            hay = (r["search"] or "").split()
            matched = sum(1 for t in qt if any(h.startswith(t) for h in hay))
            s = matched * 2.0 + (4.0 if all_matched else 0.0) - (r["rank"] or 0) * 0.3 + KIND_BOOST.get(r["kind"], 0)
            if r["kind"] == "place": s += PLACE_TYPES.get(r["category"] or "", 1.0) * 0.5
            if r["housenumber"] and r["housenumber"].lower() in qt: s += 3.0
            if r["name"] and norm(r["name"]) == " ".join(qt): s += 3.0
            if center: s -= math.log1p(dist_km(center[0], center[1], r["lat"], r["lon"])) * 0.6
            d = self._feature(r); d["_score"] = s; res.append(d)
        res.sort(key=lambda d: -d["_score"])
        return res[:limit]

    def _feature(self, r):
        cat = (r["category"] or "").replace("_", " ")
        detail = {"address": "address", "street": "street" + (" - " + r["city"] if r["city"] else ""),
                  "place": cat or "place", "poi": cat or "place"}.get(r["kind"], r["kind"])
        return {"kind": r["kind"], "id": r["id"], "label": label_of(r), "detail": detail, "lat": r["lat"], "lon": r["lon"],
                "category": r["category"], "osm": r["osm"]}

    def reverse(self, lat, lon, radius_m=150):
        """the nearest address (or named thing) to a point, or None"""
        c = self.places()
        if c is None: return None
        best = None
        for rad in (radius_m, radius_m * 6):
            dlat = rad / 111320.0; dlon = rad / (111320.0 * max(0.05, math.cos(math.radians(lat))))
            try:
                rows = c.execute("SELECT f.* FROM features_rtree r JOIN features f ON f.id = r.id WHERE r.minlat >= ? AND r.maxlat <= ? "
                                 "AND r.minlon >= ? AND r.maxlon <= ? AND f.kind != 'place' LIMIT 2000", (lat - dlat, lat + dlat, lon - dlon, lon + dlon)).fetchall()
            except sqlite3.OperationalError:
                return None
            for r in rows:
                d = dist_km(lat, lon, r["lat"], r["lon"]) * 1000 + (0 if r["kind"] == "address" else 25)
                if best is None or d < best[0]: best = (d, r)
            if best: break
        if not best: return None
        out = self._feature(best[1]); out["distance_m"] = round(dist_km(lat, lon, best[1]["lat"], best[1]["lon"]) * 1000)
        return out

    # ---- waypoints
    @staticmethod
    def _wp_row(r):
        return {"id": r["id"], "name": r["name"], "notes": r["notes"] or "", "lat": r["lat"], "lon": r["lon"],
                "color": r["color"] or "#ff3b6b", "created": r["created"], "updated": r["updated"]}

    def waypoints(self):
        return [self._wp_row(r) for r in self.wp().execute("SELECT * FROM waypoints ORDER BY lower(name)")]

    def add_waypoint(self, name, lat, lon, notes="", color=""):
        name = str(name or "").strip()[:120] or "Waypoint"; lat = float(lat); lon = float(lon)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError("lat/lon out of range")
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self.wp_lock:
            c = self.wp()
            cur = c.execute("INSERT INTO waypoints(name, notes, lat, lon, color, created, updated) VALUES(?,?,?,?,?,?,?)",
                            (name, str(notes or "")[:2000], lat, lon, _color(color), now, now))
            c.commit()
            return self._wp_row(c.execute("SELECT * FROM waypoints WHERE id=?", (cur.lastrowid,)).fetchone())

    def update_waypoint(self, wid, fields):
        sets, vals = [], []
        for k in ("name", "notes", "lat", "lon", "color"):
            if k in fields:
                v = fields[k]
                if k == "name": v = str(v or "").strip()[:120] or "Waypoint"
                elif k == "notes": v = str(v or "")[:2000]
                elif k == "color": v = _color(v)
                else: v = float(v)
                sets.append(k + "=?"); vals.append(v)
        with self.wp_lock:
            c = self.wp()
            if sets:
                c.execute("UPDATE waypoints SET %s, updated=? WHERE id=?" % ",".join(sets), vals + [time.strftime("%Y-%m-%dT%H:%M:%S"), int(wid)])
                c.commit()
            r = c.execute("SELECT * FROM waypoints WHERE id=?", (int(wid),)).fetchone()
            return self._wp_row(r) if r else None

    def delete_waypoint(self, wid):
        with self.wp_lock:
            c = self.wp(); n = c.execute("DELETE FROM waypoints WHERE id=?", (int(wid),)).rowcount; c.commit(); return n > 0

    def export_gpx(self):
        out = ['<?xml version="1.0" encoding="UTF-8"?>',
               '<gpx version="1.1" creator="cyberdeck offline map" xmlns="http://www.topografix.com/GPX/1/1">']
        for w in self.waypoints():
            out.append('  <wpt lat="%.7f" lon="%.7f"><name>%s</name>%s<time>%sZ</time></wpt>' % (
                w["lat"], w["lon"], xml_escape(w["name"]), "<desc>%s</desc>" % xml_escape(w["notes"]) if w["notes"] else "", w["created"] or ""))
        out.append("</gpx>")
        return "\n".join(out) + "\n"

    def import_gpx(self, data):
        """waypoints (<wpt>) and, if there are none, route / track points with names, from GPX text. Returns how many were added."""
        root = ET.fromstring(data if isinstance(data, (bytes, str)) else bytes(data))
        def local(tag): return tag.rsplit("}", 1)[-1]
        def child(el, name):
            for c in el:
                if local(c.tag) == name: return (c.text or "").strip()
            return ""
        pts = [el for el in root.iter() if local(el.tag) == "wpt"]
        if not pts: pts = [el for el in root.iter() if local(el.tag) in ("rtept", "trkpt") and child(el, "name")]
        n = 0
        for el in pts[:20000]:
            try: lat, lon = float(el.get("lat")), float(el.get("lon"))
            except (TypeError, ValueError): continue
            notes = child(el, "desc") or child(el, "cmt")
            self.add_waypoint(child(el, "name") or "%.5f, %.5f" % (lat, lon), lat, lon, notes); n += 1
        return n


def _color(c):
    c = str(c or "").strip()
    return c if re.fullmatch(r"#[0-9a-fA-F]{6}", c) else "#ff3b6b"
