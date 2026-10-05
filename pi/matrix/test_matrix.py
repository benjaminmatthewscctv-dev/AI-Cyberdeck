"""Tests for the matrix service: map matching, the speed sign, attachments, the HTTP API. Run on the Pi:
    cd ~/ledmatrix && venv/bin/python -m pytest -q test_matrix.py
"""
import asyncio
import json
import threading
import time
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import attachments as att
import glyphs
import matrixd
from speedlimit import SpeedLimits, convert, parse_limit

# Two roads crossing near (34.7300, -86.5860): Main St runs north-south (35 mph), Oak Ave east-west (no limit, residential),
# plus a one-way northbound ramp 25 m east of Main.
ROADS = [
    {"type": "way", "id": 1, "tags": {"highway": "secondary", "name": "Main St", "maxspeed": "35 mph"},
     "geometry": [{"lat": 34.7250, "lon": -86.5860}, {"lat": 34.7350, "lon": -86.5860}]},
    {"type": "way", "id": 2, "tags": {"highway": "residential", "name": "Oak Ave"},
     "geometry": [{"lat": 34.7300, "lon": -86.5910}, {"lat": 34.7300, "lon": -86.5810}]},
    {"type": "way", "id": 3, "tags": {"highway": "primary", "name": "Fast Rd", "maxspeed:forward": "55 mph", "maxspeed:backward": "45 mph"},
     "geometry": [{"lat": 34.7400, "lon": -86.6000}, {"lat": 34.7400, "lon": -86.5900}]},
]


def finder():
    calls = []
    s = SpeedLimits(fetcher=lambda lat, lon, r: (calls.append((lat, lon, r)), ROADS)[1])
    s.fetch(34.73, -86.586)
    return s, calls


def test_parse_and_convert():
    assert parse_limit("35 mph") == (35.0, "mph") and parse_limit("50") == (50.0, "km/h")
    assert parse_limit("none") is None and parse_limit("US:urban") is None and parse_limit(None) is None
    assert parse_limit("40 mph;35 mph") == (40.0, "mph")
    assert round(convert(50, "km/h", "mph")) == 31 and round(convert(35, "mph", "km/h")) == 56


def test_nearest_road_and_heading():
    s, _ = finder()
    m = s.match(34.7320, -86.58605, course=0, moving=True)            # on Main St, heading north
    assert m["way"]["tags"]["name"] == "Main St" and s.limit_for(m)["limit"] == 35 and not s.limit_for(m)["estimated"]
    # at the crossing, heading east: Oak Ave wins thanks to the heading
    s.current = None
    m = s.match(34.73001, -86.58599, course=90, moving=True)
    info = s.limit_for(m)
    assert info["road"] == "Oak Ave" and info["estimated"] and info["limit"] == 25
    assert s.limit_for(m, "km/h")["limit"] == 40
    # far from everything
    assert s.match(34.80, -86.50, 0, True) is None and s.limit_for(None)["limit"] is None


def test_direction_specific_limits():
    s, _ = finder()
    east = s.limit_for(s.match(34.74001, -86.595, course=90, moving=True))
    s.current = None
    west = s.limit_for(s.match(34.74001, -86.595, course=270, moving=True))
    assert east["limit"] == 55 and west["limit"] == 45


def test_hysteresis_keeps_the_current_road():
    s, _ = finder()
    s.match(34.7320, -86.58605, course=0, moving=True)
    # drifting past the Oak Ave junction while still on Main heading north: stays Main
    m = s.match(34.73003, -86.58603, course=10, moving=True)
    assert m["way"]["tags"]["name"] == "Main St"


def test_fetch_rules():
    s, calls = finder()
    assert len(calls) == 1 and len(s.ways) == 3 and calls[0][2] == 1500
    assert not s.needs_fetch(34.7305, -86.586)
    assert s.needs_fetch(34.745, -86.586)                               # 1.6 km north: beyond 60% of the radius
    s.fetched_at -= 4000
    assert s.needs_fetch(34.73, -86.586)                                # half an hour old
    bad = SpeedLimits(fetcher=lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
    bad.fetch(1, 2)
    assert "offline" in bad.error and not bad.needs_fetch(1, 2)          # waits before trying again
    bad.retry_at = 0
    assert bad.needs_fetch(1, 2)


def test_speed_sign_states():
    lit = lambda img: sum(1 for p in glyphs.pixels_of(img) if p != (0, 0, 0))
    ok = glyphs.speed_sign(35, 30)
    assert ok.getpixel((0, 0)) == (200, 200, 200) and ok.getpixel((8, 12)) in [(0, 220, 90), (0, 0, 0)]
    over = glyphs.speed_sign(35, 45)
    assert over.getpixel((0, 0)) == (255, 0, 0)
    assert glyphs.speed_sign(35, 45, blink=True).getpixel((0, 0)) == (0, 0, 0)
    est = glyphs.speed_sign(25, 20, estimated=True)
    assert est.getpixel((0, 0)) == (200, 120, 0)
    assert lit(glyphs.speed_sign(100, 60)) > 20 and lit(glyphs.speed_sign(None, None, no_fix=True)) > 10
    assert glyphs.pixel_command(0, 255, 0, 0).hex() == "bc01010000ff0000ff55"


def test_speed_attachment_takes_over_while_moving(tmp_path):
    a = att.SpeedLimit("speed")
    a.limits = finder()[0]
    ctx = att.Ctx(gps={"fix": 1, "lat": 34.7320, "lon": -86.58605, "mph": 45, "kmh": 72, "course": 0})
    asyncio.run(a.poll(ctx))
    assert a.info["limit"] == 35 and a.info["speed"] == 45 and a.takeover(ctx)
    assert a.render(ctx).frames[0].getpixel((0, 0)) in [(255, 0, 0), (0, 0, 0)]       # over: red, blinking
    a.settings["drive_mode"] = "off"
    assert not a.takeover(ctx)
    a.settings.update(drive_mode="auto", estimates=False)
    ctx.gps.update(lat=34.73001, lon=-86.58599, course=90, mph=20)
    a.limits.current = None
    asyncio.run(a.poll(ctx))
    assert a.info["limit"] is None and a.info["road"] == "Oak Ave"
    asyncio.run(a.poll(att.Ctx(gps={"fix": 0})))
    assert a.takeover(ctx) and a.render(att.Ctx()).frames                # GPS lost right after driving: searching screen
    a.moving_until = time.time() - 200                                   # three minutes without confirmed movement
    assert not a.takeover(ctx) and a.render(att.Ctx()) is None            # parked: back to the rotation


def test_manager_add_update_order_and_custom(tmp_path):
    saved = []
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "countdown.py").write_text((Path(__file__).parent / "custom" / "countdown.py").read_text())
    (custom / "broken.py").write_text("this is not python(")
    cfg = {}
    m = att.Manager(cfg, lambda: saved.append(1), custom)
    assert [i["kind"] for i in m.items] == ["gps", "guardian", "climate", "clock", "speed"]
    assert "countdown" in m.kinds and "broken.py" in m.custom_errors
    t = m.add("ticker", {"text": "Hi", "color": "#ff0000"})
    t2 = m.add("ticker", {"text": "Two"})
    assert t["id"] == "ticker" and t2["id"] == "ticker-2"
    with pytest.raises(ValueError):
        m.add("clock")                                                   # one clock only
    with pytest.raises(ValueError):
        m.update("speed", settings={"drive_mode": "sometimes"})
    m.update("clock", enabled=False, seconds=9, settings={"h24": True})
    m.reorder(["ticker-2", "clock"])
    assert [i["id"] for i in m.items][:2] == ["ticker-2", "clock"] and m.get("clock")["seconds"] == 9
    cd = m.add("countdown", {"date": "2030-01-01"})
    assert cd["obj"].render(att.Ctx()).frames
    m.remove("ticker")
    assert cfg["attachments"][0]["id"] == "ticker-2" and saved
    again = att.Manager(cfg, lambda: None, custom)                       # survives a restart
    assert [i["id"] for i in again.items] == [i["id"] for i in m.items] and again.get("clock")["obj"].settings["h24"] is True


class FakeDisplay:
    def __init__(self):
        self.client, self.address, self.frames, self.error, self.connected_since, self.shown = None, "AA", 0, "", 0, None
        self.current = glyphs.blank()


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(matrixd, "IMAGES", tmp_path / "images")
    monkeypatch.setattr(matrixd, "CONFIG", tmp_path / "config.json")
    cfg = {"brightness": 0.35}
    st, ctx = matrixd.State(), att.Ctx(images_dir=tmp_path / "images")
    mgr = att.Manager(cfg, lambda: None, tmp_path / "custom")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), matrixd.make_handler(cfg, st, FakeDisplay(), mgr, ctx, "secret-token"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", st, mgr, cfg
    srv.shutdown()


def call(base, path, body=None, method=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"),
                                 headers={"content-type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, (json.loads(r.read()) if "json" in r.headers.get("content-type", "") else r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_api(server):
    base, st, mgr, cfg = server
    code, page = call(base, "/")
    assert code == 200 and b"Deck Matrix" in page
    assert call(base, "/api/text", {"text": "Hello"})[0] == 200 and st.message["kind"] == "text"
    assert call(base, "/api/text", {"text": ""})[0] == 400
    assert call(base, "/api/icon", {"name": "car"})[0] == 200 and call(base, "/api/icon", {"name": "nope"})[0] == 400
    assert call(base, "/api/pixels", {"pixels": [[255, 0, 0]] * 256})[0] == 200
    assert call(base, "/api/brightness", {"value": 2})[0] == 200 and cfg["brightness"] == 1.0
    code, r = call(base, "/api/attachments", {"kind": "ticker", "settings": {"text": "From the page"}})
    assert code == 200 and mgr.get(r["id"])
    assert call(base, f"/api/attachments/{r['id']}", {"enabled": False})[0] == 200 and not mgr.get(r["id"])["enabled"]
    assert call(base, f"/api/attachments/{r['id']}/show", {})[0] == 200 and st.message["kind"] == "ticker"
    assert call(base, "/api/attachments/nope", {"enabled": True})[0] == 404
    assert call(base, f"/api/attachments/{r['id']}", method="DELETE")[0] == 200 and not mgr.get(r["id"])
    # pictures
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (64, 64), (0, 255, 0)).save(buf, "PNG")
    code, up = call(base, "/api/images?name=" + urllib.parse.quote("../../evil name.png"), raw=buf.getvalue(), ctype="image/png")
    assert code == 200 and up["name"] == "evil_name.png"
    assert call(base, "/api/images/evil_name.png/show", {})[0] == 200 and st.message["kind"] == "image"
    # GPS simulator
    assert call(base, "/api/gps/simulate", {"lat": 34.73, "lon": -86.586, "mph": 30, "course": 90})[0] == 200 and st.sim["course"] == 90
    assert call(base, "/api/gps/simulate", {"off": True})[0] == 200 and st.sim is None
    state = call(base, "/api/state")[1]
    assert {"display", "gps", "attachments", "images", "icons"} <= set(state) and state["images"][0]["name"] == "evil_name.png"
    assert len(call(base, "/api/frame")[1]["pixels"]) == 256


def test_remote_requests_need_the_token(server):
    base, st, mgr, cfg = server

    class Remote(matrixd.make_handler(cfg, st, FakeDisplay(), mgr, att.Ctx(), "secret-token")):
        pass
    h = Remote.__new__(Remote)
    h.client_address = ("192.168.1.50", 5555)

    class Hdr(dict):
        def get(self, k, d=None):
            return super().get(k.lower(), d)
    h.headers = Hdr()
    assert not h._authed()
    h.headers = Hdr({"authorization": "Bearer wrong"})
    assert not h._authed()
    h.headers = Hdr({"authorization": "Bearer secret-token"})
    assert h._authed()


def test_simulator_moves_along_the_heading():
    lat, lon = matrixd.move(34.73, -86.586, 90, 1000)
    assert abs(lat - 34.73) < 1e-4 and 0.0105 < lon + 86.586 < 0.0115   # about 1 km east


def test_trip_log_and_summary(tmp_path):
    a = att.SpeedLimit("speed")
    a.limits = finder()[0]
    ctx = att.Ctx(images_dir=tmp_path / "images", gps={"fix": 0, "visible": 3})
    a.settings["drive_mode"] = "on"
    asyncio.run(a.poll(ctx))                                             # searching: logged, satellites on the sign
    assert a.info == {"fix": False, "sats": 3}
    sign = a.render(ctx).frames[0]
    assert any(p == (255, 170, 0) for p in glyphs.pixels_of(sign))       # "S3" in amber
    lat = 34.7300
    base = time.time()                                                   # fixes a second apart, starting now
    # north along Main St at 40 mph (17.9 m/s), polled every second, but positions arrive unevenly the way the module
    # delivers them: sometimes a poll sees no new position, sometimes two seconds of movement at once
    pattern = [1, 0, 2, 1, 1, 0, 2, 1]
    t = base
    for step in pattern:
        lat += step * 17.9 / 110540
        ctx.gps = {"fix": 1, "lat": lat, "lon": -86.58605, "mph": 40.0, "kmh": 64.4, "course": 0, "sats": 9, "visible": 11, "fix_t": t}
        asyncio.run(a.poll(ctx))
        t += 1.0
    assert a.info["derived_mph"] is not None and abs(a.info["derived_mph"] - 40) < 3
    ctx.gps = {"fix": 1, "lat": 34.73, "lon": -86.586, "mph": 30, "simulated": True}
    asyncio.run(a.poll(ctx))                                             # simulated drives are never logged
    a.trip.close()
    files = list((tmp_path / "trips").glob("trip-*.jsonl"))
    assert len(files) == 1
    s = att.trip_summary(files[0])
    assert s["rows"] == 9 and s["fix_pct"] == 89 and s["max_sats"] == 9 and s["max_mph"] == 40 and s["mapped_limit_pct"] == 100
    assert s["speed_check_mph"] is not None and s["speed_check_mph"] < 3


def test_dimming():
    import dimming
    from datetime import date, datetime
    rise, sset = dimming.sun_times(date(2026, 10, 5), 34.7304, -86.5861)      # Huntsville, Pi clock in Central time
    assert rise.strftime("%H:%M") >= "06:30" and rise.strftime("%H:%M") <= "07:10", rise
    assert sset.strftime("%H:%M") >= "18:15" and sset.strftime("%H:%M") <= "18:50", sset
    cfg = {"brightness": 0.5}
    lvl, info = dimming.effective(cfg, None, datetime(2026, 10, 5, 12, 0))
    assert lvl == 0.35 and info["period"] == "day" and info["location"] == "home"
    lvl, info = dimming.effective(cfg, {"fix": 1, "lat": 34.7, "lon": -86.4}, datetime(2026, 10, 5, 22, 0))
    assert lvl == 0.10 and info["period"] == "night" and info["location"] == "gps"
    dimming.update(cfg, {"mode": "schedule", "night_start": "21:30", "night_end": "06:15", "night": 0.05, "day": 0.2})
    assert dimming.effective(cfg, None, datetime(2026, 10, 5, 23, 0))[0] == 0.05
    assert dimming.effective(cfg, None, datetime(2026, 10, 6, 5, 0))[0] == 0.05
    assert dimming.effective(cfg, None, datetime(2026, 10, 6, 7, 0))[0] == 0.2
    assert dimming.effective(cfg, None, datetime(2026, 10, 6, 7, 0))[1]["next_change"] == "21:30"
    dimming.update(cfg, {"mode": "manual"})
    assert dimming.effective(cfg)[0] == 0.5
    for bad in ({"mode": "disco"}, {"night_start": "25:99x"}, {"lat": 120}):
        with pytest.raises(Exception):
            dimming.update(cfg, bad)
    assert dimming.update(cfg, {"day": 9})["day"] == 1.0 and dimming.update(cfg, {"night": 0})["night"] == dimming.MIN


def test_dimming_api(server):
    base, st, mgr, cfg = server
    code, r = call(base, "/api/dimming", {"mode": "sun", "day": 0.2, "night": 0.06})
    assert code == 200 and r["dimming"]["mode"] == "sun" and r["dimming"]["period"] in ("day", "night")
    assert call(base, "/api/dimming", {"mode": "loud"})[0] == 400
    assert call(base, "/api/brightness", {"value": 0.4})[0] == 200 and cfg["dimming"]["mode"] == "manual" and cfg["brightness"] == 0.4
    assert call(base, "/api/state")[1]["dimming"]["effective"] == 0.4


def test_stale_gps_never_shows_a_speed():
    a = att.SpeedLimit("speed")
    a.limits = finder()[0]
    a.settings["drive_mode"] = "on"
    ctx = att.Ctx(gps={"fix": 1, "lat": 34.7320, "lon": -86.58605, "mph": 40, "course": 0, "sats": 9, "fix_t": time.time()})
    asyncio.run(a.poll(ctx))
    assert a.info["fix"] and a.info["limit"] == 35
    a.fix_seen_at -= 30                                                  # no new fix stamp for 30 s (Pi clock)
    asyncio.run(a.poll(ctx))
    assert a.info["fix"] is False
    frame = a.render(ctx).frames[0]
    assert glyphs.pixels_of(frame) == glyphs.pixels_of(glyphs.speed_sign(None, None, no_fix=True, sats=a.info.get("sats")))


def test_worker_silence_drops_the_fix(monkeypatch):
    calls = {"n": 0}

    def fake_get(url, headers=None, timeout=5):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": True, "thermo": {}, "gps": {"fix": 1, "lat": 34.7, "lon": -86.5, "mph": 60, "last_fix": {"t": time.time()}}}
        raise OSError("no route to host")

    clock = {"t": 1000.0}
    monkeypatch.setattr(matrixd, "_get", fake_get)
    monkeypatch.setattr(matrixd.time, "time", lambda: clock["t"])

    async def fast_sleep(_):
        clock["t"] += 1.0
        if clock["t"] > 1010:
            raise asyncio.CancelledError
    monkeypatch.setattr(matrixd.asyncio, "sleep", fast_sleep)
    st, ctx = matrixd.State(), att.Ctx()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(matrixd.poll_worker({"worker": "http://a", "workers": ["http://a", "http://b"]}, st, ctx))
    assert ctx.gps["fix"] == 0 and ctx.gps.get("stale") and not st.worker_ok


def test_usb_link_is_tried_first(monkeypatch):
    seen = []

    def fake_get(url, headers=None, timeout=5):
        seen.append(url)
        if not url.startswith(matrixd.USB_WORKER):
            raise OSError("no wifi")
        return {"ok": True, "thermo": {"temperature": 20, "humidity": 50}, "gps": {"fix": 1, "lat": 1.0, "lon": 2.0, "mph": 3, "last_fix": {"t": 5}}}

    monkeypatch.setattr(matrixd, "_get", fake_get)

    async def stop(_):
        raise asyncio.CancelledError
    monkeypatch.setattr(matrixd.asyncio, "sleep", stop)
    st, ctx = matrixd.State(), att.Ctx()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(matrixd.poll_worker({"worker": "http://192.168.1.184:8090", "workers": ["http://100.124.191.33:8090"]}, st, ctx))
    assert seen == [matrixd.USB_WORKER + "/sensors"] and st.worker_url == matrixd.USB_WORKER and ctx.gps["fix"] == 1


def test_corrections_beat_estimates_and_the_map(tmp_path):
    s, _ = finder()
    s.use_overrides(tmp_path / "limits.json")
    m = s.match(34.73001, -86.58599, course=90, moving=True)             # Oak Ave: estimated 25
    assert s.limit_for(m)["estimated"]
    assert s.correct([m["way"]["id"]], 30, "mph", "Oak Ave") == 1
    info = s.limit_for(m)
    assert info["limit"] == 30 and not info["estimated"] and info["source"] == "your correction"
    assert s.limit_for(m, "km/h")["limit"] == 48
    again = SpeedLimits(fetcher=lambda *a: ROADS)
    again.fetch(34.73, -86.586)
    again.use_overrides(tmp_path / "limits.json")                       # survives a restart
    assert again.limit_for(again.match(34.73001, -86.58599, 90, True))["limit"] == 30
    assert again.same_road(again.ways[0]) == [1]
    assert again.uncorrect(2) and again.limit_for(again.match(34.73001, -86.58599, 90, True))["estimated"]


def test_correction_api(server):
    base, st, mgr, cfg = server
    assert call(base, "/api/speed/correct", {"limit": 55})[0] == 409          # not on a road yet
    sp = mgr.get("speed")["obj"]
    sp.limits = finder()[0]
    sp.limits.use_overrides(Path(cfg.get("_tmp", ".")) / "limits-test.json")
    sp.limits.match(34.7320, -86.58605, course=0, moving=True)
    assert call(base, "/api/speed/correct", {"limit": 500})[0] == 400
    code, r = call(base, "/api/speed/correct", {"limit": 40, "scope": "road"})
    assert code == 200 and r["road"] == "Main St" and r["segments"] == 1
    assert call(base, "/api/state")[1]["corrections"]["1"]["limit"] == 40.0
    assert call(base, "/api/speed/uncorrect/1", {})[0] == 200 and "1" not in sp.limits.overrides
    Path("limits-test.json").unlink(missing_ok=True)


def _drive_rows(start, n, lat0=34.73, mph=40.0, alt=180.0):
    return [{"t": start + i, "fix": 1, "sats": 9, "lat": lat0 + i * 17.9 / 110540, "lon": -86.586, "alt": alt + i * 0.5,
             "gps_mph": mph, "derived_mph": mph, "course": 0, "limit": 35, "estimated": False, "road": "Main St"} for i in range(n)]


def test_trips_split_summary_and_exports(tmp_path):
    import xml.etree.ElementTree as ET
    import trips
    rows = (_drive_rows(1000, 60) + [{"t": 1060 + i, "fix": 0, "sats": 0} for i in range(30)]   # a short dropout: same drive
            + _drive_rows(1090, 20) + [{"t": 2000 + i, "fix": 0} for i in range(5)]           # parked an hour without a lock
            + _drive_rows(5000, 40, mph=70))
    f = tmp_path / "trip-19700101-000000.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n{broken line from a power cut")
    assert len(trips.read_rows(f)) == len(rows)
    drives = trips.split_drives(trips.read_rows(f))
    assert [len(d) for d in drives] == [110, 40]
    out = trips.split_file(f)
    assert len(out) == 2 and not f.exists() and trips.split_file(out[0]) == [out[0]]      # a clean drive is left alone
    s = trips.summary(out[1])
    assert s["max_mph"] == 70 and s["over_limit_s"] == 40 and s["alt_min_ft"] == 591 and s["roads"] == ["Main St"]
    assert 0.4 < s["miles"] < 0.48                                     # 39 steps of 17.9 m
    r1 = trips.read_rows(out[0])
    gpx = ET.fromstring(trips.to_gpx(r1, "test"))
    ns = {"g": "http://www.topografix.com/GPX/1/1"}
    pts = gpx.findall(".//g:trkpt", ns)
    assert len(pts) == 80 and pts[0].find("g:ele", ns).text == "180.0" and pts[0].find("g:time", ns).text.endswith("Z")
    kml = ET.fromstring(trips.to_kml(r1, "test"))
    assert kml.find(".//{http://www.opengis.net/kml/2.2}coordinates").text.count(",") == 160
    gj = trips.to_geojson(r1, "test")
    assert len(gj["features"][0]["geometry"]["coordinates"]) == 80 and len(gj["features"][0]["geometry"]["coordinates"][0]) == 3
    csv = trips.to_csv(r1).splitlines()
    assert csv[0].startswith("t,time,fix") and len(csv) == 111 and ",590.6," in csv[1]
    mp = trips.map_points(r1, every=2)
    assert mp["cols"][0] == "t" and len(mp["points"]) == 55


def test_trip_routes(server, monkeypatch, tmp_path):
    base, st, mgr, cfg = server
    monkeypatch.setattr(matrixd, "TRIPS", tmp_path / "trips")
    (tmp_path / "trips").mkdir()
    (tmp_path / "trips" / "trip-20261005-044500.jsonl").write_text("\n".join(json.dumps(r) for r in _drive_rows(1000, 30)))
    code, page = call(base, "/trip")
    assert code == 200 and b"leaflet" in page
    lst = call(base, "/api/trips")[1]["trips"]
    assert lst[0]["name"] == "trip-20261005-044500.jsonl" and lst[0]["rows"] == 30
    assert call(base, "/api/trips/trip-20261005-044500.summary")[1]["max_mph"] == 40
    assert len(call(base, "/api/trips/trip-20261005-044500.points")[1]["points"]) == 30
    code, gpx = call(base, "/api/trips/trip-20261005-044500.gpx")
    assert code == 200 and gpx.startswith(b"<?xml") and b"<trkpt" in gpx
    assert call(base, "/api/trips/trip-20261005-044500.exe")[0] == 404
    assert call(base, "/api/trips/../../etc/passwd.gpx")[0] == 404
    assert call(base, "/api/trips/trip-20261005-044500.jsonl", method="DELETE")[0] == 200 and not call(base, "/api/trips")[1]["trips"]


def test_searching_screen_never_shows_digits():
    lit = lambda img: [(i % 16, i // 16) for i, p in enumerate(glyphs.pixels_of(img)) if p == (255, 170, 0)]
    assert len(lit(glyphs.speed_sign(None, None, no_fix=True, sats=12))) == 12          # one dot per satellite
    assert len(lit(glyphs.speed_sign(None, None, no_fix=True, sats=40))) == 12          # capped
    assert lit(glyphs.speed_sign(None, None, no_fix=True, sats=-1)) == []              # "not reported yet"
    assert lit(glyphs.speed_sign(None, None, no_fix=True, sats=None)) == []


def test_parked_rotation_readouts():
    g = att.GuardianStatus("guardian")
    assert g.state({}) == ("yellow", "GUARDIAN OFFLINE")
    assert g.state({"reachable": False, "alerts": 2}) == ("yellow", "GUARDIAN OFFLINE")
    base = {"reachable": True, "pending_holds": 0, "open_requests": 0, "alerts": 0,
            "totals": {"stopped": 22, "ads_blocked": 10707, "adult_blocked": 8, "scam_calls": 0}}
    assert g.state(base) == ("green", "ALL CLEAR")
    text, rgb = g.readout(base)
    assert text == "ALL CLEAR - 22 THREATS - 10.7K ADS - 8 ADULT" and rgb == (0, 200, 80)
    assert g.state({**base, "pending_holds": 2}) == ("yellow", "2 SITES HELD FOR REVIEW")
    assert g.state({**base, "open_requests": 1}) == ("yellow", "1 QUESTION WAITING")
    assert g.state({**base, "alerts": 1, "pending_holds": 1})[0] == "red"
    show = g.render(att.Ctx(guardian={**base, "alerts": 1}))
    assert show.frames[0].getpixel((3, 3)) == (255, 30, 30) and len(show.frames) > 5
    gs = att.GpsStatus("gps")
    assert gs.render(att.Ctx(gps={})) is None
    locked = gs.render(att.Ctx(gps={"fix": 1, "sats": 9, "visible": 12})).frames[0]
    colours = set(glyphs.pixels_of(locked))
    assert (255, 170, 0) in colours and (0, 220, 90) in colours                 # 12 heard (amber) / 9 locked (green)
    searching = gs.render(att.Ctx(gps={"fix": 0, "sats": 0, "visible": 5})).frames[0]
    assert (255, 40, 40) in set(glyphs.pixels_of(searching))                   # red 0: no lock
    assert gs.status(att.Ctx(gps={"fix": 0, "sats": 3, "visible": 5})) == {"heard": 5, "locked": 0, "fix": False}


def test_layout_upgrade_adds_gps_readout(tmp_path):
    cfg = {"attachments": [{"id": "clock", "kind": "clock"}, {"id": "guardian", "kind": "guardian", "seconds": 3},
                           {"id": "speed", "kind": "speed", "settings": {"drive_mode": "on"}}]}
    m = att.Manager(cfg, lambda: None, tmp_path)
    assert [i["id"] for i in m.items] == ["gps", "clock", "guardian", "speed"] and m.get("guardian")["seconds"] == 10
    assert cfg["layout_version"] == att.LAYOUT_VERSION
    m2 = att.Manager(cfg, lambda: None, tmp_path)                              # only once
    assert [i["id"] for i in m2.items] == ["gps", "clock", "guardian", "speed"]


def test_readable_scrolling_text():
    strip = glyphs.text_strip("HI ALL", (255, 255, 255))
    lit = lambda x: any(strip.getpixel((x, y)) != (0, 0, 0) for y in range(16))
    cols = [x for x in range(strip.width) if lit(x)]
    rows = {y for x in cols for y in range(16) if strip.getpixel((x, y)) != (0, 0, 0)}
    assert rows == {5, 6, 7, 8, 9}                                          # 5 rows, centred
    gaps, run = [], 0
    for x in range(cols[0], cols[-1] + 1):
        if lit(x):
            if run:
                gaps.append(run)
            run = 0
        else:
            run += 1
    assert min(gaps) >= 2 and max(gaps) == 4                                # 2 blank columns between letters, 4 between words
    frames = glyphs.scroll("HELLO", (0, 255, 0))
    assert len(frames) == glyphs.text_strip("HELLO", (0, 255, 0)).width - 15      # one frame per pixel of travel
    changed = max(sum(a != b for a, b in zip(glyphs.pixels_of(f1), glyphs.pixels_of(f2))) for f1, f2 in zip(frames, frames[1:]))
    assert changed <= 50                                                    # few pixels per step: under 0.2 s to redraw


def test_stale_judged_on_the_pis_clock():
    a = att.SpeedLimit("speed")
    a.limits = finder()[0]
    ctx = att.Ctx(gps={"fix": 1, "lat": 34.7320, "lon": -86.58605, "mph": 40, "course": 0, "sats": 9, "fix_t": 10.0})   # UNO Q clock far off
    asyncio.run(a.poll(ctx))
    assert a.info["fix"] and a.info["speed"] == 40                           # a stamp from another clock is not "old"
    ctx.gps["fix_t"] = 11.0
    asyncio.run(a.poll(ctx))
    assert a.info["fix"]


def test_map_ahead_and_quick_retries():
    calls = []
    s = SpeedLimits(fetcher=lambda lat, lon, r: (calls.append((lat, lon, r)), ROADS)[1])
    s.fetch(34.73, -86.586, 31.0, course=0)                       # 70 mph heading north
    lat, lon, r = calls[-1]
    assert 34.73 + 1300 / 110540 < lat < 34.73 + 1600 / 110540 and abs(lon + 86.586) < 1e-4 and r == 3000
    assert not s.needs_fetch(34.73, -86.586)                      # the car is still well inside the area
    assert not s.needs_fetch(34.73 + 2500 / 110540, -86.586)      # 1 km past the centre: not yet
    assert s.needs_fetch(34.73 + 3300 / 110540, -86.586)          # 1.8 km past the centre: next area
    bad = SpeedLimits(fetcher=lambda *a: (_ for _ in ()).throw(RuntimeError("timed out")))
    t0 = time.time()
    bad.fetch(1, 2, 30.0, 90)
    assert 25 < bad.retry_at - t0 < 35                            # first retry after 30 s, not 5 minutes
    bad.retry_at = 0
    bad.fetch(1, 2, 30.0, 90)
    assert 55 < bad.retry_at - t0 < 65


def test_unknown_limit_shows_big_speed():
    img = glyphs.speed_sign(None, 71, estimated=False)
    px = glyphs.pixels_of(img)
    big = [p for i, p in enumerate(px) if 2 <= i // 16 <= 8 and p == (0, 220, 90)]
    assert len(big) > 15                                           # 71 in the large digits, green
    assert (110, 110, 110) in px                                   # "MPH" underneath
