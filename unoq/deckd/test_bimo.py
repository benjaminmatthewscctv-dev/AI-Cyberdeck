"""python -m pytest unoq/deckd/test_bimo.py"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import State
import bimo


def test_exchange_row_shape_and_limits():
    r = bimo.exchange(" what is 2+2 ", "four" * 2000, speaker="Ben")
    assert r["user"] == "what is 2+2" and len(r["assistant"]) == 4000 and r["where"] == "deck" and r["speaker"] == "Ben" and r["t"] > 1e9


def test_record_writes_local_log_and_skips_errors(tmp_path):
    log = tmp_path / "ex.jsonl"
    f = bimo.BimoFeed({"bimo": {"brain_url": "", "feed": True, "log": str(log)}}, State())
    assert f.enabled() is False                                           # no brain_url: local copy only
    assert f.record("hello", "hi there", speaker="Ben") is not None
    assert f.record("hello", "The model server is offline (x).") is None  # never feed failures
    assert f.record("", "x") is None
    rows = [json.loads(l) for l in open(log, encoding="utf-8")]
    assert len(rows) == 1 and rows[0]["user"] == "hello" and rows[0]["assistant"] == "hi there"
