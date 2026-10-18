"""Early warnings: feed parsing, filtering, privacy, community gating, mining, phone delivery."""
import asyncio
import json
import time

import httpx
import pytest

from guardian.guardian_addons import cues
from guardian.guardian_addons.watch import SOURCES, parse_date, parse_feed, strip_html, topics_for

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>
<item><title>Scammers impersonate the IRS in new gift card scheme</title><link>https://example.gov/a1</link>
<description>By Staff&lt;br&gt; Callers claim to be from the IRS and demand payment in gift cards. Call John Smith at 256-555-0199. &lt;a href="x"&gt;Read more &amp;gt;&lt;/a&gt;</description>
<pubDate>Thu, 17 Sep 2026 10:00:00 -04:00</pubDate><guid isPermaLink="false">a1</guid></item>
<item><title>Agency announces new office hours</title><link>https://example.gov/a2</link><description>Nothing to see.</description>
<pubDate>September 28, 2026 | 12:41PM</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>r/Scams</title>
<entry><author><name>/u/SomeVictim42</name><uri>https://www.reddit.com/user/SomeVictim42</uri></author>
<content type="html">&lt;div&gt;&lt;p&gt;A man called saying he was from my bank's fraud department and that I must move my money to a safe account right now. My number is 334-555-0142.&lt;/p&gt;&lt;/div&gt; submitted by /u/SomeVictim42 [link] [comments]</content>
<id>t3_abc123</id><link href="https://www.reddit.com/r/Scams/comments/abc123/bank_call/"/><updated>2026-09-30T14:02:11+00:00</updated>
<title>Got a call from "my bank" today</title></entry></feed>"""


from datetime import datetime, timedelta, timezone
# the community post must be "this week" whenever the suite runs, not only the week the fixture was written
_RECENT = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
ATOM = ATOM.replace("2026-09-30T14:02:11+00:00", _RECENT)
# the official alerts are "older than this week" but must stay inside the feed's age window: 10 and 20 days ago
RSS = RSS.replace("Thu, 17 Sep 2026 10:00:00 -04:00", (datetime.now(timezone.utc) - timedelta(days=20)).strftime("%a, %d %b %Y %H:%M:%S +0000"))
RSS = RSS.replace("September 28, 2026 | 12:41PM", (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%B %d, %Y | %I:%M%p"))


def _app(tmp_path, monkeypatch=None, community=True):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    os.environ["WATCH_COMMUNITY"] = "1" if community else "0"
    from tests.test_api import client as _c, login
    c, db = _c.__wrapped__(tmp_path)
    login(c)
    return c, db


@pytest.fixture(autouse=True)
def _clean():
    yield
    cues.set_extra([])
    import os
    os.environ.pop("WATCH_COMMUNITY", None)


def _mock(routes):
    def handler(req: httpx.Request):
        for key, resp in routes.items():
            if key in str(req.url):
                return resp(req) if callable(resp) else resp
        return httpx.Response(404)
    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_parsers():
    items = parse_feed(RSS.encode())
    assert [i["guid"] for i in items] == ["a1", "https://example.gov/a2"]
    twenty_days_ago = (datetime.now(timezone.utc) - timedelta(days=20)).timestamp()
    assert items[0]["published"] and abs(items[0]["published"] - twenty_days_ago) < 86400 * 2
    assert items[1]["published"] is not None                                 # "September 28, 2026 | 12:41PM"
    assert "Read more" not in items[0]["body"] and "<" not in items[0]["body"]
    a = parse_feed(ATOM.encode())[0]
    assert a["link"].startswith("https://www.reddit.com/") and a["guid"] == "t3_abc123" and "submitted by" not in a["body"]
    assert parse_date("2026-09-30T14:02:11+00:00") and parse_date("garbage") is None
    assert strip_html("<p>Hello <b>there</b> .</p><script>x()</script>") == "Hello there."
    assert strip_html("thanks to /u/Some_User-1 and u/other99 for the tip") == "thanks to [user] and [user] for the tip"
    assert set(topics_for("IRS agents demand gift cards")) == {"Government impersonation", "Gift cards"}
    with pytest.raises(ValueError):
        parse_feed(b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa">]><rss><channel/></rss>')


def test_fetch_filters_redacts_and_never_stores_authors(tmp_path):
    c, db = _app(tmp_path)
    w = c.app.state.watch
    w.http_factory = _mock({"press-release-consumer-protection": httpx.Response(200, text=RSS), "r/Scams": httpx.Response(200, text=ATOM)})
    r = asyncio.run(w.run("ftc_actions"))                 # a filtered source: the office-hours item is dropped
    assert r["ok"] and r["added"] == 1 and r["kept"] == 1
    assert asyncio.run(w.run("ftc_actions"))["added"] == 0                    # same items never stored twice
    assert asyncio.run(w.run("reddit_scams"))["added"] == 1
    dump = "\n".join(db.conn.iterdump())
    assert "SomeVictim42" not in dump and "334-555-0142" not in dump and "256-555-0199" not in dump
    assert "fraud department" not in dump                 # a community post's body is never stored, only its headline and link
    assert "[PHONE]" in dump                              # the official excerpt is kept, with the number redacted
    v = c.get("/api/admin/watch").json()
    assert {i["tier"] for i in v["items"]} == {"official", "community"}
    off = next(i for i in v["items"] if i["tier"] == "official")
    assert set(off["topics"]) >= {"Government impersonation", "Gift cards"} and off["link"] == "https://example.gov/a1"
    trend = {x["topic"]: x for x in v["trending"]}        # the community post is from this week; the September alert is older
    assert trend["Bank and payment impersonation"]["this_week"] == 1
    assert c.get("/api/admin/watch?tier=community").json()["items"][0]["label"].startswith("Reddit")
    assert c.get("/api/admin/watch?topic=Gift cards").json()["items"][0]["title"].startswith("Scammers impersonate")
    assert c.get("/api/admin/status").json()["watch"]["items"] == 2
    w.http_factory = _mock({"ic3.gov": httpx.Response(429)})
    assert "rate limited" in asyncio.run(w.run("ic3_psa"))["note"]
    w.http_factory = _mock({"ic3.gov": httpx.Response(200, text="<html>not a feed")})
    assert not asyncio.run(w.run("ic3_psa"))["ok"]


def test_community_sources_are_off_without_the_switch(tmp_path):
    c, db = _app(tmp_path, community=False)
    w = c.app.state.watch
    w.http_factory = _mock({"r/Scams": httpx.Response(200, text=ATOM)})
    r = asyncio.run(w.run("reddit_scams"))
    assert not r["ok"] and "WATCH_COMMUNITY" in r["note"] and not w.due("reddit_scams")
    v = c.get("/api/admin/watch").json()
    assert v["community"] is False and next(s for s in v["sources"] if s["source"] == "reddit_scams")["allowed"] is False
    assert {s["tier"] for s in SOURCES.values()} == {"official", "news", "community"}


def test_phone_gets_official_warnings_only(tmp_path):
    c, db = _app(tmp_path)
    w = c.app.state.watch
    w.http_factory = _mock({"gd-rss.xml": httpx.Response(200, text=RSS), "r/Scams": httpx.Response(200, text=ATOM)})
    asyncio.run(w.run("ftc_alerts")); asyncio.run(w.run("reddit_scams"))
    assert c.get("/api/watch/latest").status_code == 401
    tok = c.post("/api/devices/tokens", json={"name": "phone", "kind": "phone"}).json()["token"]
    items = c.get("/api/watch/latest", headers={"Authorization": f"Bearer {tok}"}).json()["items"]
    assert len(items) == 2 and all(i["label"] == "FTC consumer alerts" for i in items) and "excerpt" in items[0]


def test_warnings_feed_the_phrase_miner(tmp_path):
    c, db = _app(tmp_path)
    w, t = c.app.state.watch, c.app.state.tactics
    w.http_factory = _mock({"r/Scams": httpx.Response(200, text=ATOM)})
    asyncio.run(w.run("reddit_scams"))
    s = t.s
    s.llm_provider, s.llm_model, s.llm_base_url = "openai", "stub", "http://llm.local/v1"
    seen = {}

    def llm(req: httpx.Request):
        body = json.loads(req.content)
        seen["user"] = body["messages"][1]["content"]
        seen["system"] = body["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"phrases": [{"signal": "payment_odd", "phrase": "you need to buy the equipment first"}]}'}}]})
    t.http_factory = _mock({"sitemap.xml": httpx.Response(200, text="<urlset></urlset>"), "chat/completions": llm})
    r = asyncio.run(t.run())
    assert r["ok"] and r["warnings"] == 1 and r["proposed"] == 1
    assert "member of the public" in seen["system"] and "safe account" in seen["user"]
    assert "334-555-0142" not in seen["user"] and "SomeVictim42" not in seen["user"]     # the model never sees the personal bits
    p = t.list("proposed")[0]
    assert p["phrase"] == "you need to buy the equipment first" and p["source"].startswith("https://www.reddit.com/") and p["status"] == "proposed"
    assert c.get("/api/admin/watch").json()["items"][0]["mined"] is True
    assert asyncio.run(t.run()).get("warnings", 0) == 0                                  # each item is read once
