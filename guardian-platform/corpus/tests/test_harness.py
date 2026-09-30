import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))
import asyncio
from corpus import feeds, scoring
from corpus.__main__ import build_report, render_md
DATA = Path(__file__).resolve().parents[1] / "data"


def _samples():
    return feeds.load_local(DATA / "phish_extra.txt", 1, "phish") + feeds.load_local(DATA / "legit_extra.txt", 0, "legit")


def test_offline_scoring_separates_seed_sets():
    res = asyncio.run(scoring.run_scoring(_samples(), "offline"))
    c = scoring.confusion(res, 50)
    assert c["fp"] == 0, [r.url for r in res if r.label == 0 and r.score >= 50]
    assert c["recall"] >= 0.8, [r.url for r in res if r.label == 1 and r.score < 50]


def test_report_and_ablation_shapes(tmp_path):
    res = asyncio.run(scoring.run_scoring(_samples(), "offline"))
    rep = build_report(res, 50, "t")
    assert rep["metrics"]["tp"] + rep["metrics"]["fn"] == 15
    assert any(s["signal"] == "brand_junk" for s in rep["per_signal"])
    assert rep["ablation"] and "recall_delta" in rep["ablation"][0]
    md = render_md(rep)
    assert "Threshold sweep" in md and "brand_junk" in md
    p = tmp_path / "r.jsonl"; scoring.save_results(res, p)
    assert len(scoring.load_results(p)) == len(res)
    d = scoring.diff_runs(res, res, 50)
    assert d["new_false_blocks"] == 0 and d["new_misses"] == 0


def test_feed_parsers(tmp_path):
    (tmp_path / "urlhaus.csv").write_text("# comment\nid,dateadded,url,url_status,last_online,threat,tags,urlhaus_link,reporter\n"
                                          "1,2026-01-01,http://bad.example/x.exe,online,2026-01-01,malware_download,exe,l,r\n")
    (tmp_path / "tranco.csv").write_text("1,google.com\n2,youtube.com\n")
    (tmp_path / "openphish.txt").write_text("http://p1.example/\nhttp://p2.example/\n")
    assert feeds.load_urlhaus(tmp_path / "urlhaus.csv")[0].meta["threat"] == "malware_download"
    assert [s.url for s in feeds.load_tranco(tmp_path / "tranco.csv", top=1)] == ["https://google.com/"]
    assert len(feeds.load_openphish(tmp_path / "openphish.txt")) == 2
