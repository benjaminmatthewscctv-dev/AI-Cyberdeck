"""#31 hash-pinning in the threat-feed layer: a poisoned update is refused and the previous copy kept."""
from pathlib import Path

from guardian.config import Settings
from guardian.feeds import FeedStore


def _feeds(tmp_path):
    return FeedStore(Settings(data_dir=Path(tmp_path), offline=True))


def test_accept_list_pins_and_refuses(tmp_path):
    f = _feeds(tmp_path)
    url = "https://feed.example/list"
    big = {f"bad{i}.example" for i in range(100)}
    ok, _ = f.accept_list(url, "v1-" + "\n".join(sorted(big)), big)
    assert ok and f.pins[url]["entries"] == 100 and not f.pins[url]["refused"]
    # same content again (hash unchanged) is accepted
    assert f.accept_list(url, "v1-" + "\n".join(sorted(big)), big)[0]
    # a changed list that lost more than 30% of entries is refused
    small = {f"bad{i}.example" for i in range(50)}
    ok, reason = f.accept_list(url, "v2-" + "\n".join(sorted(small)), small)
    assert ok is False and "fell" in reason and f.pins[url]["refused"] is True and f.pins[url]["entries"] == 100
    pins = {p["url"]: p for p in f.pin_view()}
    assert pins[url]["refused"] is True


def test_accept_list_refuses_essential_host(tmp_path):
    f = _feeds(tmp_path)
    url = "https://feed.example/list"
    base = {f"bad{i}.example" for i in range(100)}
    assert f.accept_list(url, "base", base)[0]
    poisoned = set(base) | {"raw.githubusercontent.com"}
    ok, reason = f.accept_list(url, "poisoned", poisoned)
    assert ok is False and "node needs" in reason


def test_pins_persist_across_restart(tmp_path):
    f = _feeds(tmp_path)
    url = "https://feed.example/list"
    hosts = {f"bad{i}.example" for i in range(100)}
    f.accept_list(url, "v1", hosts)
    f2 = _feeds(tmp_path)                                                           # reloads pins from disk
    assert f2.pins.get(url, {}).get("entries") == 100
