"""python -m pytest unoq/deckd/test_stats.py"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import yaml
from core import State
import stats


def getter(d):
    s = State()
    for k, v in d.items(): s.set(k, v)
    return s.get


def test_flatten_nested_json():
    out = stats.flatten({"counts": {"map": 1, "ble": 0}, "moving": False, "radios": {"ble": "scanning"}, "list": [1, 2]}, "road")
    assert out == {"road.counts.map": 1, "road.counts.ble": 0, "road.moving": False, "road.radios.ble": "scanning", "road.list": "1, 2"}


def test_xref_two_fixes_distance_and_rating():
    a = {"fix": 1, "lat": 48.1173, "lon": 11.5167, "sats": 9}
    b = {"fix": 1, "lat": 48.11735, "lon": 11.5167, "sats": 7}      # ~5.6 m north
    x = stats.xref(a, b)
    assert 5 < x["distance_m"] < 7 and x["agree"] == "good" and x["best"] == "both" and x["sats"] == "9 / 7"
    assert stats.xref(a, {"fix": 0})["best"] == "UNO Q"
    assert stats.xref({"fix": -1}, {"fix": 0})["agree"] == "no fix" and stats.xref({}, {})["distance_m"] is None


def test_tile_formats_and_colours():
    g = getter({"gps.fix": 1, "gps.sats": 8, "gps.visible": 12, "gps.best_cno": 18, "sys.cpu": 93.4, "road.moving": True,
                "radar.alert": "", "ai.status": "ready", "t0": time.time() - 42})
    assert stats.render_tile({"label": "fix", "source": "gps.fix", "kind": "fix"}, g) == ("fix", "^fix")
    assert stats.render_tile({"label": "fix", "source": "gps.nope", "kind": "fix"}, g) == ("fix", "!none")
    assert stats.render_tile({"label": "sats", "source": "gps.sats", "extra": "gps.visible", "fmt": "{}/{}"}, g) == ("sats", "8/12")
    assert stats.render_tile({"label": "C/N0", "source": "gps.best_cno", "fmt": "{:.0f}", "unit": " dB", "warn_below": 30, "bad_below": 20}, g) == ("C/N0", "!18 dB")
    assert stats.render_tile({"label": "CPU", "source": "sys.cpu", "fmt": "{:.0f}", "unit": "%", "warn_above": 80}, g) == ("CPU", "~93%")
    assert stats.render_tile({"label": "moving", "source": "road.moving", "kind": "bool"}, g) == ("moving", "^yes")
    assert stats.render_tile({"label": "link", "source": "road.moving", "kind": "bool", "true_text": "up", "false_text": "down"}, g) == ("link", "^up")
    assert stats.render_tile({"label": "radar", "source": "radar.alert", "kind": "text", "bad_if_set": True}, g) == ("radar", "--")
    assert stats.render_tile({"label": "AI", "source": "ai.status", "kind": "text"}, g) == ("AI", "ready")
    assert stats.render_tile({"label": "age", "source": "t0", "kind": "age"}, g)[1] in ("42s", "43s")
    assert stats.render_tile({"label": "missing", "source": "nothing.here", "fmt": "{:.1f}", "unit": " m"}, g) == ("missing", "--")
    # commas never reach the line protocol, and lengths are capped
    lab, val = stats.render_tile({"label": "a,very,long,label,indeed", "source": "ai.status", "kind": "text", "unit": ",,,,,,,,,,,,,,,,,,,,,,,,,,"}, g)
    assert "," not in lab + val and len(lab) <= stats.LABEL_MAX and len(val) <= stats.VALUE_MAX


def test_lines_full_then_diff():
    pages = [{"title": "GPS", "tiles": [{"label": "sats", "source": "gps.sats"}, {"label": "fix", "source": "gps.fix", "kind": "fix"}]},
             {"title": "ROAD", "tiles": [{"label": "ALPR", "source": "road.counts.map", "bad_above": 0}]}]
    full = stats.build(pages, getter({"gps.sats": 5, "gps.fix": 1, "road.counts.map": 0}))
    out = stats.lines(full)
    assert out == ["X,0,T,GPS", "X,0,0,sats,5", "X,0,1,fix,^fix", "X,1,T,ROAD", "X,1,0,ALPR,0"]
    later = stats.build(pages, getter({"gps.sats": 6, "gps.fix": 1, "road.counts.map": 0}))
    assert stats.lines(later, full) == ["X,0,0,sats,6"]
    assert stats.lines(later, later) == []


def test_shipped_config_builds_every_tile():
    cfg = yaml.safe_load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml"), encoding="utf-8"))
    assert 1 <= len(cfg["stats"]) <= stats.PAGES and all(len(p["tiles"]) <= stats.TILES for p in cfg["stats"])
    full = stats.build(cfg["stats"], State().get)                      # an empty state must still render (dashes, "none")
    assert all(len(v[0]) <= stats.LABEL_MAX and len(v[1]) <= stats.VALUE_MAX for k, v in full.items() if k[1] != "T")
    assert "stats_sources" in cfg and "road" in cfg["stats_sources"]


class FakeGiga:
    def __init__(self): self.sent = []; self.stats_sent = False
    def send(self, line): self.sent.append(line)


def test_feed_resends_everything_after_a_reconnect():
    cfg = {"stats": [{"title": "GPS", "tiles": [{"label": "sats", "source": "gps.sats"}]}], "stats_sources": {}}
    st = State(); st.set("links.giga", True); st.set("gps.sats", 4)
    g = FakeGiga(); feed = stats.StatsFeed(cfg, st, g)
    feed.push(); assert g.sent == ["X,0,T,GPS", "X,0,0,sats,4"]
    feed.push(); assert len(g.sent) == 2                                # nothing changed: nothing sent
    st.set("gps.sats", 5); feed.push(); assert g.sent[-1] == "X,0,0,sats,5"
    g.stats_sent = False; feed.push(); assert g.sent[-2:] == ["X,0,T,GPS", "X,0,0,sats,5"]   # hello from the GIGA: full set again
    assert st.get("stats.pages")[0]["tiles"][0] == ["sats", "5"]
    assert feed.tile_action(0, 0) == "" and feed.tile_action(9, 9) == ""
