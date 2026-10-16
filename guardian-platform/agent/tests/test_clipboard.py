"""#15 clipboard swap: the fingerprint keeps no value, the detector fires only for same-class changes
inside two seconds, the overlay gets the plain-words warning with the first/last four characters."""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))

from sentinel import collector, interrupt  # noqa: E402
from sentinel.baseline import Baseline  # noqa: E402
from sentinel.config import Config  # noqa: E402
from sentinel.rules import RuleState  # noqa: E402

BTC_A = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"
BTC_B = "1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2"
ETH = "0x52908400098527886E0F7030069857D2E4169EE7"
ACCT_A = "0123 4567 8901 2345"
ACCT_B = "9876-5432-1098-7654"


def test_fingerprint_keeps_class_hash_and_four_characters_only():
    fp = collector.fingerprint(BTC_A)
    assert fp["class"] == "crypto" and fp["head"] == "bc1q" and fp["tail"] == "5mdq" and len(fp["hash"]) == 64
    assert BTC_A not in str(fp) and BTC_A[4:-4] not in str(fp)
    assert collector.fingerprint(ETH)["class"] == "crypto"
    assert collector.fingerprint(ACCT_A)["class"] == "number"
    assert collector.fingerprint("hello mum") is None and collector.fingerprint("") is None
    assert collector.fingerprint(BTC_A)["hash"] != collector.fingerprint(BTC_B)["hash"]
    assert collector.classify_clipboard(" " + BTC_A + "\n") == "crypto"


def test_swap_fires_only_for_a_different_value_of_the_same_class_within_two_seconds():
    d = collector.SwapDetector(window_s=2.0)
    fa, fb, fe, na, nb = (collector.fingerprint(v) for v in (BTC_A, BTC_B, ETH, ACCT_A, ACCT_B))
    assert d.observe(None, 1.0) is None
    assert d.observe(fa, 1.0) is None                    # first copy
    assert d.observe(fa, 1.5) is None                    # still the same value
    ev = d.observe(fb, 2.4)                              # swapped 1.4 s later
    assert ev and ev["kind"] == "clipboard_swap" and ev["class"] == "crypto"
    assert ev["was"] == "bc1q…5mdq" and ev["now"] == "1BvB…NVN2"
    assert BTC_A not in str(ev) and BTC_B not in str(ev)
    assert d.observe(fb, 3.0) is None                    # the swapped value sitting there is not another swap
    assert d.observe(fe, 10.0) is None                   # a new copy long after: a normal day
    assert d.observe(na, 10.5) is None                   # crypto -> account number: a different class, not a swap
    assert d.observe(nb, 11.0)["class"] == "number"      # account number -> other account number in 0.5 s: swap
    d2 = collector.SwapDetector()
    d2.observe(fa, 1.0)
    assert d2.observe(fb, 3.5) is None                   # 2.5 s: the person copied something else themselves


def test_swap_message_is_plain_and_shows_only_the_ends():
    msg = collector.swap_message({"class": "crypto", "was": "bc1q…5mdq", "now": "1BvB…NVN2"})
    assert msg.startswith("What you pasted is not what you copied.")
    assert "bc1q…5mdq" in msg and "1BvB…NVN2" in msg and "payment addresses" in msg
    assert "account numbers" in collector.swap_message({"class": "number", "was": "0123…2345", "now": "9876…7654"})


def test_rule_opens_a_session_without_the_values():
    r = RuleState(Baseline(started=0))
    out, trig = r.evaluate({"t": 5.0, "kind": "clipboard_swap", "class": "crypto", "was": "bc1q…5mdq", "now": "1BvB…NVN2"})
    assert trig == "open" and out == [{"t": 5.0, "kind": "clipboard", "kind2": "crypto", "swap": True, "rule": "H8s"}]


def test_overlay_acknowledge_kind_posts_nothing():
    posted = []
    ov = interrupt.Overlay(available=False)
    ov._user_started({"kind": "clipboard_swap", "post": posted.append})
    ov._user_started({"kind": "remote_tool", "post": posted.append})
    time.sleep(0.2)
    assert posted == ["user_started"]
    assert "clipboard_swap" in interrupt.ACKNOWLEDGE_KINDS


def test_agent_tick_shows_the_warning_and_opens_a_session(tmp_path, monkeypatch, caplog):
    from sentinel import __main__ as main_mod
    monkeypatch.setattr(main_mod, "HOME", tmp_path)
    monkeypatch.setattr(interrupt, "report_event", lambda *a, **k: None)
    ag = main_mod.Agent(Config(server="https://box.test", token="gd_x", mode="shadow"))
    ag.baseline.started = 0
    ag.overlay = interrupt.Overlay(available=False)
    ag.downloads.folder = tmp_path                         # nothing of the real Downloads folder in a test
    monkeypatch.setattr(ag.procs, "poll", lambda: [])
    monkeypatch.setattr(collector, "window_titles", lambda: [])
    clip = {"text": BTC_A}
    monkeypatch.setattr(collector, "_clipboard_text", lambda: clip["text"])
    ag.tick()
    assert ag.session is None and ag.overlay._state == {}
    clip["text"] = BTC_B
    ag.tick()
    assert ag.overlay._state["kind"] == "clipboard_swap"
    assert ag.overlay._state["message"].startswith("What you pasted is not what you copied.")
    assert ag.session is not None and any(e.get("rule") == "H8s" for e in ag.session.events)
    assert BTC_A not in caplog.text and BTC_B not in caplog.text and BTC_A not in str(ag.session.events)
    ag.tick()                                              # the swapped value still there: no second warning
    assert ag.overlay.updated == 0 and sum(1 for e in ag.session.events if e.get("rule") == "H8s") == 1
