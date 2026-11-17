"""tests for the offline map: python -m unittest test_offline_map  (the OSM import test needs pyosmium)"""
import json, os, shutil, sys, tempfile, threading, unittest, urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geoindex, offline_map  # noqa: E402

SAMPLE_OSM = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
  <node id="1" lat="32.7767" lon="-96.7970"><tag k="place" v="city"/><tag k="name" v="Dallas"/></node>
  <node id="2" lat="32.9483" lon="-96.7299"><tag k="place" v="city"/><tag k="name" v="Richardson"/></node>
  <node id="3" lat="32.7800" lon="-96.8000"><tag k="addr:housenumber" v="1200"/><tag k="addr:street" v="North Main Street"/>
    <tag k="addr:city" v="Dallas"/><tag k="addr:postcode" v="75201"/></node>
  <node id="4" lat="32.7810" lon="-96.8010"><tag k="addr:housenumber" v="1204"/><tag k="addr:street" v="North Main Street"/></node>
  <node id="5" lat="32.9490" lon="-96.7300"><tag k="addr:housenumber" v="1200"/><tag k="addr:street" v="Main Street"/>
    <tag k="addr:city" v="Richardson"/></node>
  <node id="6" lat="32.7790" lon="-96.7990"><tag k="amenity" v="cafe"/><tag k="name" v="Café Neon"/>
    <tag k="addr:housenumber" v="88"/><tag k="addr:street" v="Elm Street"/></node>
  <node id="10" lat="32.7700" lon="-96.8100"/><node id="11" lat="32.7710" lon="-96.8110"/><node id="12" lat="32.7720" lon="-96.8120"/>
  <node id="13" lat="32.7730" lon="-96.8100"/>
  <way id="100"><nd ref="10"/><nd ref="11"/><nd ref="12"/><tag k="highway" v="residential"/><tag k="name" v="Pecan Hollow Drive"/></way>
  <way id="101"><nd ref="10"/><nd ref="11"/><nd ref="13"/><nd ref="10"/><tag k="building" v="house"/>
    <tag k="addr:housenumber" v="77"/><tag k="addr:street" v="Pecan Hollow Drive"/></way>
</osm>
"""

GPX = """<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
<wpt lat="32.80" lon="-96.75"><name>Camp &amp; Fuel</name><desc>good diesel</desc></wpt>
<wpt lat="33.00" lon="-97.00"><name>Trailhead</name></wpt></gpx>"""


class IndexTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        try:
            import osmium  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("pyosmium not installed")
        path = os.path.join(cls.dir, "sample.osm")
        with open(path, "w", encoding="utf-8") as f: f.write(SAMPLE_OSM)
        cls.counts = geoindex.import_osm(path, os.path.join(cls.dir, "places.db"), default_state="TX", log=lambda *a: None)
        cls.ix = geoindex.Index(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_counts(self):
        self.assertEqual(self.counts, {"place": 2, "address": 4, "poi": 1, "street": 1})

    def test_abbreviations_and_city(self):
        r = self.ix.search("1200 n main st dallas")
        self.assertEqual(r[0]["label"], "1200 North Main Street, Dallas, TX 75201")

    def test_nearby_ranks_first(self):
        near_richardson = self.ix.search("1200 main", 32.95, -96.73)
        self.assertIn("Richardson", near_richardson[0]["label"])
        near_dallas = self.ix.search("1200 main", 32.78, -96.80)
        self.assertIn("Dallas", near_dallas[0]["label"])

    def test_missing_city_filled_from_nearest_town(self):
        r = self.ix.search("1204 north main")
        self.assertEqual(r[0]["label"], "1204 North Main Street, Dallas, TX")

    def test_way_address_and_street(self):
        self.assertTrue(self.ix.search("77 pecan hollow")[0]["label"].startswith("77 Pecan Hollow Drive"))
        self.assertTrue(any(r["kind"] == "street" for r in self.ix.search("pecan hollow dr")))

    def test_poi_diacritics_and_prefix(self):
        r = self.ix.search("cafe ne")
        self.assertEqual(r[0]["label"].split(",")[0], "Café Neon")
        self.assertEqual(self.ix.search("texas 75201")[0]["kind"], "address")      # state name finds "TX"

    def test_place(self):
        self.assertEqual(self.ix.search("richardson")[0]["kind"], "place")

    def test_coordinates(self):
        r = self.ix.search("32.7800, -96.8000")
        self.assertEqual(r[0]["kind"], "coords"); self.assertIn("1200 North Main", r[1]["label"])

    def test_reverse(self):
        r = self.ix.reverse(32.78001, -96.80002)
        self.assertTrue(r["label"].startswith("1200 North Main Street")); self.assertLess(r["distance_m"], 5)
        self.assertIsNone(self.ix.reverse(0, 0))

    def test_waypoints_search_and_gpx(self):
        self.assertEqual(self.ix.import_gpx(GPX.encode()), 2)
        r = self.ix.search("camp")
        self.assertEqual(r[0]["kind"], "waypoint"); self.assertEqual(r[0]["label"], "Camp & Fuel")
        self.assertEqual(self.ix.search("diesel")[0]["label"], "Camp & Fuel")
        gpx = self.ix.export_gpx()
        self.assertIn("<name>Camp &amp; Fuel</name>", gpx); self.assertIn("<desc>good diesel</desc>", gpx)
        w = self.ix.search("trailhead")[0]
        self.assertEqual(self.ix.update_waypoint(w["id"], {"name": "Trail <A>", "color": "bad"})["color"], "#ff3b6b")
        self.assertTrue(self.ix.delete_waypoint(w["id"]))


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        with open(os.path.join(cls.dir, "map.pmtiles"), "wb") as f: f.write(bytes(range(256)) * 4)
        offline_map.Handler.index = geoindex.Index(cls.dir); offline_map.Handler.dd = cls.dir; offline_map.Handler.quiet = True
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), offline_map.Handler); cls.srv.allow_remote_edits = False
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d/" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); shutil.rmtree(cls.dir, ignore_errors=True)

    def req(self, path, data=None, method=None, headers=None):
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(r) as resp: return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e: return e.code, dict(e.headers), e.read()

    def test_range(self):
        code, h, body = self.req("tiles/map.pmtiles", headers={"Range": "bytes=10-19"})
        self.assertEqual((code, body, h["Content-Range"]), (206, bytes(range(10, 20)), "bytes 10-19/1024"))
        code, h, body = self.req("tiles/map.pmtiles", headers={"Range": "bytes=-4"})
        self.assertEqual(body, bytes([252, 253, 254, 255]))
        self.assertEqual(self.req("tiles/map.pmtiles", headers={"Range": "bytes=5000-"})[0], 416)
        self.assertEqual(len(self.req("tiles/map.pmtiles")[2]), 1024)

    def test_no_traversal(self):
        self.assertEqual(self.req("..%2f..%2fetc%2fpasswd")[0], 404)
        self.assertEqual(self.req("vendor/../../geoindex.py")[0], 404)

    def test_waypoint_api(self):
        code, _, body = self.req("api/waypoints", json.dumps({"name": "Gas", "lat": 32.1, "lon": -96.1}).encode(), "POST")
        self.assertEqual(code, 201); wid = json.loads(body)["waypoint"]["id"]
        code, _, body = self.req("api/waypoints/%d" % wid, json.dumps({"notes": "open 24h"}).encode(), "PUT")
        self.assertEqual(json.loads(body)["waypoint"]["notes"], "open 24h")
        self.assertEqual(json.loads(self.req("api/search?q=gas")[2])["results"][0]["id"], wid)
        self.assertEqual(self.req("api/waypoints", b'{"name":"x","lat":95,"lon":0}', "POST")[0], 400)
        self.assertTrue(json.loads(self.req("api/waypoints/%d" % wid, method="DELETE")[2])["deleted"])
        info = json.loads(self.req("api/info")[2]); self.assertTrue(info["tiles"])

    def test_search_without_index(self):
        self.assertEqual(json.loads(self.req("api/search?q=anything")[2])["results"], [])


if __name__ == "__main__":
    unittest.main()
