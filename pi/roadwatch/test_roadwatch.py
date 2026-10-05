"""python -m pytest test_roadwatch.py"""
import json
import time

import pytest

import roadwatch as rw
from alpr import AlprMap, facing
from radios import DailyHasher, Heard, classify_ble, classify_wifi

CAM = {"type": "node", "id": 42, "lat": 34.7330, "lon": -86.5860,
       "tags": {"man_made": "surveillance", "surveillance:type": "ALPR", "manufacturer": "Flock Safety", "direction": "S"}}


def test_alpr_ahead_only_in_front():
    m = AlprMap(fetcher=lambda *a: [CAM])
    m.fetch(34.73, -86.586)
    # 330 m south of the camera, driving north: warned
    hit = m.ahead(34.7300, -86.5860, 0, moving=True)
    assert hit and hit[0]["id"] == "node/42" and 300 < hit[0]["distance_m"] < 360 and hit[0]["facing"] == 180
    assert not m.ahead(34.7300, -86.5860, 180, moving=True)          # driving away
    assert not m.ahead(34.7290, -86.5860, 0, moving=True)            # 440 m: not yet
    assert m.ahead(34.7326, -86.5860, None, moving=False)             # parked 45 m away


def test_alpr_cache_survives_and_retries(tmp_path):
    p = tmp_path / "c.json"
    AlprMap(p, fetcher=lambda *a: [CAM]).fetch(34.73, -86.586)
    bad = AlprMap(p, fetcher=lambda *a: (_ for _ in ()).throw(RuntimeError("offline")))
    assert "node/42" in bad.cameras                                   # offline: the cache still warns
    t0 = time.time()
    bad.fetch(34.73, -86.586)
    assert bad.error and 25 < bad.retry_at - t0 < 35


def test_facing():
    assert facing({"camera:direction": "90"}) == 90 and facing({"direction": "NE"}) == 45 and facing({}) is None


def test_ble_signatures():
    assert classify_ble("aa:bb:cc:00:11:22", "Penguin-1234567890", [], [])[0] == "high"
    assert classify_ble("aa:bb:cc:00:11:22", None, [0x09C8], [])[0] == "medium"
    assert classify_ble("aa:bb:cc:00:11:22", None, [], ["e8ccbb38-9532-46a8-9fe5-1814df172e6f"])[0] == "high"
    assert classify_ble("aa:bb:cc:00:11:22", None, [], ["00003101-0000-1000-8000-00805f9b34fb"])[0] == "medium"
    assert classify_ble("aa:bb:cc:00:11:22", "Ben's Watch", [0x004C], [])[0] == ""


def test_wifi_signatures():
    assert classify_wifi("b4:1e:52:00:00:01", "anything")[0] == "high"
    assert classify_wifi("a4:cf:12:00:00:01", "Flock-3F2A1B")[0] == "high"
    assert classify_wifi("a4:cf:12:00:00:01", "HomeNet")[0] == ""        # an Espressif OUI alone is not evidence


def test_snapshot_hides_bystanders(tmp_path):
    h = Heard(DailyHasher(tmp_path / "k"))
    h.add_ble("11:22:33:44:55:66", "Ben's iPhone", -60, [0x004C], [])
    h.add_ble("aa:bb:cc:dd:ee:ff", "FS Ext Battery", -70, [], [])
    snap = h.snapshot()
    text = json.dumps(snap)
    assert "Ben's iPhone" not in text and "11:22:33:44:55:66" not in text
    assert "FS Ext Battery" in text and snap["ble_count"] == 2
    hasher = DailyHasher(tmp_path / "k")
    assert hasher("11:22:33:44:55:66", "2026-10-05") != hasher("11:22:33:44:55:66", "2026-10-06")


@pytest.fixture
def watch(tmp_path):
    w = rw.Watch({"matrix_alerts": True, "alert_kinds": ["map", "ble", "wifi"], "min_level": "medium"}, tmp_path)
    w.sent = []
    w.notify = lambda kind, ev: w.sent.append(kind)
    w.alpr = AlprMap(fetcher=lambda *a: [CAM])
    w.alpr.fetch(34.73, -86.586)
    return w


def test_map_warning_logged_once(watch):
    watch.update_gps({"fix": 1, "lat": 34.7300, "lon": -86.5860, "mph": 40, "course": 0})
    assert len(watch.check_map()) == 1 and watch.sent == ["map"]
    assert watch.check_map() == []                                    # once per camera, not every second
    ev = rw.read_events(watch.home)[0]
    assert ev["kind"] == "map" and ev["lat"] == 34.73 and ev["detail"]["id"] == "node/42"


def test_radio_detection_and_threshold(watch):
    assert watch.on_ble("aa:bb:cc:dd:ee:01", "Penguin-0123456789", -71, [], [])["level"] == "high"
    assert watch.on_ble("aa:bb:cc:dd:ee:02", "0123456789", -80, [], [])["level"] == "low"
    assert watch.sent == ["ble"]                                      # low confidence is logged, not flashed
    assert watch.on_ble("11:22:33:44:55:66", "Phone", -50, [0x004C], []) is None
    assert watch.on_wifi("b4:1e:52:01:02:03", "Flock-ABCDEF", 60)["level"] == "high"
    assert watch.counts["ble"] == 2 and watch.counts["wifi"] == 1


def test_nmcli_parse():
    rows = rw.parse_nmcli("B4\\:1E\\:52\\:01\\:02\\:03:Flock-ABCDEF:62\nAA\\:BB\\:CC\\:DD\\:EE\\:FF:My\\:Net:40\n")
    assert rows == [("b4:1e:52:01:02:03", "Flock-ABCDEF", 62), ("aa:bb:cc:dd:ee:ff", "My:Net", 40)]


def test_geojson(watch):
    watch.update_gps({"fix": 1, "lat": 34.7300, "lon": -86.5860, "mph": 40, "course": 0})
    watch.check_map()
    gj = rw.to_geojson(rw.read_events(watch.home))
    assert gj["features"][0]["geometry"]["coordinates"] == [-86.586, 34.73]
