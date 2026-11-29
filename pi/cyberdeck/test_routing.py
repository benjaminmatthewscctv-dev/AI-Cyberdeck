#!/usr/bin/env python3
"""Tests for routing.py with a pretend routing engine (no network):  python3 -m unittest test_routing -v"""
import json
import math
import unittest

import routing as R


def encode6(points):
    """[(lat, lon)] -> Valhalla's polyline6 (the inverse of routing.decode_polyline6)"""
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        for v, prev in ((int(round(lat * 1e6)), plat), (int(round(lon * 1e6)), plon)):
            d = v - prev; d = ~(d << 1) if d < 0 else d << 1
            while d >= 0x20: out.append(chr((0x20 | (d & 0x1F)) + 63)); d >>= 5
            out.append(chr(d + 63))
        plat, plon = int(round(lat * 1e6)), int(round(lon * 1e6))
    return "".join(out)


def trip(points, minutes):
    km = sum(R.haversine_m(a[0], a[1], b[0], b[1]) for a, b in zip(points, points[1:])) / 1000
    return {"summary": {"length": km, "time": minutes * 60},
            "legs": [{"shape": encode6(points), "maneuvers": [
                {"type": 1, "instruction": "Drive east.", "length": km, "time": minutes * 60, "begin_shape_index": 0, "street_names": ["A Street"]},
                {"type": 4, "instruction": "You have arrived.", "length": 0, "time": 0, "begin_shape_index": len(points) - 1}]}]}


def inside(ring, lat, lon):
    n, hit = len(ring) - 1, False
    for i in range(n):
        (x1, y1), (x2, y2) = ring[i], ring[i + 1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1: hit = not hit
    return hit


# three parallel roads from west to east, 0.01 deg of latitude (~1.1 km) apart; the south one is the fastest
ROADS = {"south": ([(34.000, -86.10), (34.000, -86.05), (34.000, -86.00)], 10),
         "middle": ([(34.000, -86.10), (34.010, -86.05), (34.000, -86.00)], 12),
         "north": ([(34.000, -86.10), (34.020, -86.05), (34.000, -86.00)], 15)}
ORIGIN, DEST = (34.000, -86.10), (34.000, -86.00)


class Engine:
    """answers like Valhalla: the open roads, fastest first; a road is shut when a fence contains a point of it"""

    def __init__(self, roads=ROADS, down=False):
        self.roads = roads; self.calls = []; self.down = down

    def __call__(self, body, timeout):
        self.calls.append(body)
        if self.down: raise OSError("no internet")
        rings = body.get("exclude_polygons") or []
        if sum(len(r) for r in rings) > 100: return 400, json.dumps({"error_code": 176, "error": "Exceeded maximum number of vertices"}).encode()
        open_roads = []
        for name, (pts, mins) in self.roads.items():
            dense = [(a[0] + (b[0] - a[0]) * k / 200, a[1] + (b[1] - a[1]) * k / 200) for a, b in zip(pts, pts[1:]) for k in range(201)]
            if not any(inside(r, la, lo) for r in rings for la, lo in dense): open_roads.append((mins, name, pts))
        if not open_roads: return 400, json.dumps({"error_code": 442, "error": "No path could be found for input"}).encode()
        open_roads.sort()
        if body.get("costing_options", {}).get("auto", {}).get("shortest"): open_roads.sort(key=lambda r: sum(R.haversine_m(a[0], a[1], b[0], b[1]) for a, b in zip(r[2], r[2][1:])))
        ts = [trip(p, m) for m, _n, p in open_roads]
        return 200, json.dumps({"trip": ts[0], "alternates": [{"trip": t} for t in ts[1:3]]}).encode()


class Store:
    note = ""

    def __init__(self, cams): self.r = R.Readers(cams); self.boxes = []

    def readers(self, box=None): self.boxes.append(box); return self.r


def cam(i, lat, lon): return {"id": "node/%d" % i, "lat": lat, "lon": lon, "tags": {"manufacturer": "Flock Safety"}}


def planner(cams, engine=None, **kw):
    e = engine or Engine()
    return R.Planner(Store(cams), http=e, min_gap_s=0, **kw), e


class Geometry(unittest.TestCase):
    def test_polyline_round_trip(self):
        pts = [(34.7304, -86.5861), (35.0456, -85.3097), (-1.5, 0.25)]
        got = R.decode_polyline6(encode6(pts))
        for a, b in zip(pts, got): self.assertAlmostEqual(a[0], b[0], 5); self.assertAlmostEqual(a[1], b[1], 5)

    def test_reader_beside_a_long_straight_segment_is_found(self):
        r = R.Readers([cam(1, 34.0002, -86.03), cam(2, 34.002, -86.03)])          # ~22 m and ~220 m north of the road
        hits = r.on_route([(34.0, -86.10), (34.0, -86.00)], 35)                   # one 9 km segment
        self.assertEqual([h["id"] for h in hits], ["node/1"])
        self.assertLess(abs(hits[0]["off_m"] - 22), 3)
        self.assertLess(abs(hits[0]["along_m"] - 6430), 150)

    def test_readers_come_back_in_route_order(self):
        r = R.Readers([cam(1, 34.0, -86.02), cam(2, 34.0, -86.08), cam(3, 34.0, -86.05)])
        self.assertEqual([h["id"] for h in r.on_route(ROADS["south"][0], 35)], ["node/2", "node/3", "node/1"])

    def test_fence_contains_the_readers_circle(self):
        c = cam(1, 34.0, -86.05); rings, n = R.fences([c], 35)
        self.assertEqual((len(rings), n, len(rings[0])), (1, 1, 4))
        for k in range(36):                                                       # every point 35 m from the reader is inside
            a = math.radians(k * 10)
            self.assertTrue(inside(rings[0], 34.0 + 35 * math.sin(a) / 110540.0, -86.05 + 35 * math.cos(a) / (111320.0 * math.cos(math.radians(34.0)))))

    def test_fences_join_readers_at_one_junction_and_stop_at_the_limit(self):
        junction = [cam(1, 34.0, -86.05), cam(2, 34.0003, -86.0502)]              # ~40 m apart
        rings, n = R.fences(junction, 35)
        self.assertEqual((len(rings), n, len(rings[0])), (1, 2, 5))
        many = [cam(i, 34.0 + i * 0.01, -86.05) for i in range(60)]               # far apart: 4 corners each
        rings, n = R.fences(many, 35)
        self.assertEqual(n, len(rings)); self.assertLessEqual(sum(len(r) for r in rings), 100)
        self.assertEqual(n, 25)
        rings, n = R.fences(many, 35, max_vertices=10000, max_outline_m=1e9)      # an engine of your own: all of them
        self.assertEqual(n, 60)


class Plans(unittest.TestCase):
    def test_fastest_is_the_least_time_of_what_the_engine_offers(self):
        roads = dict(ROADS); roads["south"] = (ROADS["south"][0], 20)             # now the engine's first answer is "middle"; fine either way
        p, e = planner([], Engine(roads))
        r = p.plan(ORIGIN, DEST)
        self.assertEqual(r["durationS"], 12 * 60); self.assertEqual(len(e.calls), 1)
        self.assertEqual(r["steps"][0]["type"], "depart"); self.assertEqual(r["steps"][-1]["type"], "arrive")
        self.assertEqual(r["steps"][0]["instruction"], "Drive east")
        self.assertEqual(r["geometry"][0], [-86.1, 34.0])                         # [lon, lat], as nav.py reads it

    def test_shortest_asks_for_and_takes_the_least_distance(self):
        roads = dict(ROADS); roads["south"] = (ROADS["south"][0], 30)             # shortest road, slowest
        p, e = planner([], Engine(roads))
        self.assertEqual(p.plan(ORIGIN, DEST, pref="shortest")["durationS"], 30 * 60)
        self.assertTrue(e.calls[0]["costing_options"]["auto"]["shortest"])
        self.assertEqual(p.plan(ORIGIN, DEST, pref="fastest")["durationS"], 12 * 60)

    def test_plain_plan_counts_readers_but_does_not_avoid_them(self):
        p, e = planner([cam(1, 34.0, -86.05)])
        r = p.plan(ORIGIN, DEST)
        self.assertEqual((r["durationS"], r["plan"]["readers_on_route"], len(e.calls)), (600, 1, 1))
        self.assertIn("passes 1 plate reader", R.summary(r["plan"]))

    def test_covert_takes_the_road_without_readers(self):
        p, e = planner([cam(1, 34.0, -86.05), cam(2, 34.010, -86.05)])            # readers on south and middle
        r = p.plan(ORIGIN, DEST, covert=True)
        self.assertEqual(r["durationS"], 15 * 60)                                 # north
        pl = r["plan"]
        self.assertEqual((pl["readers_on_route"], pl["readers_avoided"], pl["extra_s"]), (0, 1, 300))
        self.assertIn("avoids 1 plate reader", R.summary(pl)); self.assertIn("5 minutes longer", R.summary(pl))

    def test_covert_keeps_the_fewest_readers_when_none_is_clean(self):
        cams = [cam(1, 34.0, -86.05), cam(2, 34.0, -86.03), cam(3, 34.010, -86.05), cam(4, 34.020, -86.05)]   # 2 on south, 1 each on the others
        p, e = planner(cams)
        r = p.plan(ORIGIN, DEST, covert=True)
        self.assertEqual(r["plan"]["readers_on_route"], 1)
        self.assertEqual(r["durationS"], 12 * 60)                                 # one reader either way: the quicker of the two
        self.assertEqual(len(r["plan"]["unavoidable"]), 1)

    def test_a_reader_at_the_destination_is_reported_not_fenced(self):
        p, e = planner([cam(1, 34.0, -86.0002)])                                  # ~18 m from the door: on every road
        r = p.plan(ORIGIN, DEST, covert=True)
        self.assertEqual((r["durationS"], r["plan"]["readers_on_route"]), (600, 1))
        self.assertFalse(any(c.get("exclude_polygons") for c in e.calls))
        self.assertIn("could not be avoided", R.summary(r["plan"]))

    def test_a_far_slower_clean_road_is_not_taken(self):
        roads = {"south": ROADS["south"], "north": (ROADS["north"][0], 120)}      # the only clean road takes 12 times as long
        p, e = planner([cam(1, 34.0, -86.05)], Engine(roads))
        r = p.plan(ORIGIN, DEST, covert=True)
        self.assertEqual((r["durationS"], r["plan"]["readers_on_route"]), (600, 1))

    def test_covert_asks_for_the_reader_map_of_the_routes_area(self):
        p, e = planner([cam(1, 34.0, -86.05)])
        p.plan(ORIGIN, DEST, covert=True)
        s, w, n, ea = p.store.boxes[-1]
        self.assertTrue(s < 34.0 < n and w < -86.10 and ea > -86.00)
        p.plan(ORIGIN, DEST)
        self.assertIsNone(p.store.boxes[-1])                                      # a plain plan never goes to the network for readers

    def test_no_reader_map_is_said(self):
        r = R.Planner(Store([]), http=Engine(), min_gap_s=0).plan(ORIGIN, DEST, covert=True)
        self.assertEqual(r["durationS"], 600); self.assertIn("no reader map", R.summary(r["plan"]))

    def test_engine_down_and_no_road_are_different_errors(self):
        with self.assertRaises(R.RouteUnavailable): planner([], Engine(down=True))[0].plan(ORIGIN, DEST)
        with self.assertRaises(R.RouteError): planner([], Engine({}))[0].plan(ORIGIN, DEST)

    def test_request_budget_is_kept(self):
        roads = {"r%02d" % i: ([(34.0, -86.10), (34.0 + 0.004 * i, -86.05), (34.0, -86.00)], 10 + i) for i in range(30)}
        cams = [cam(i, 34.0 + 0.004 * i, -86.05) for i in range(30)]               # a reader on every one of 30 roads
        p, e = planner(cams, Engine(roads))
        r = p.plan(ORIGIN, DEST, covert=True, max_requests=4, fill_m=0)
        self.assertLessEqual(len(e.calls), 4); self.assertEqual(r["plan"]["readers_on_route"], 1)
        self.assertTrue(r["plan"]["note"])

    def test_heading_is_sent_when_moving(self):
        p, e = planner([])
        p.plan(ORIGIN, DEST, heading=91.4)
        self.assertEqual((e.calls[0]["locations"][0]["heading"], e.calls[0]["locations"][0]["heading_tolerance"]), (91, 60))
        p.plan(ORIGIN, DEST)
        self.assertNotIn("heading", e.calls[-1]["locations"][0])


if __name__ == "__main__":
    unittest.main()
