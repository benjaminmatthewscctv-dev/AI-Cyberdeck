"""Checker additions for area 2: short-link expansion, the qr kind, and the new message cues."""
import asyncio

from guardian.guardian_features.checker import Checker, expand, is_shortener, score_text


class FakeFetcher:
    """A pretend internet: {url: (status, location)}; records every request it was asked to make."""

    def __init__(self, table, slow=0.0):
        self.table, self.slow, self.calls = table, slow, []

    async def __call__(self, method, url, timeout):
        self.calls.append((method, url))
        if self.slow:
            await asyncio.sleep(self.slow)
        return self.table.get(url)


def test_expand_follows_up_to_three_hops_and_scores_the_final_host():
    f = FakeFetcher({"http://bit.ly/3abc": (301, "https://t.co/xyz"),   # a bare "bit.ly/3abc" is tried as http://
                     "https://t.co/xyz": (302, "/hop"),                      # relative Location
                     "https://t.co/hop": (307, "http://usps-redeliver.top/pay"),
                     "http://usps-redeliver.top/pay": (200, None)})
    assert asyncio.run(expand("bit.ly/3abc", f)) == "http://usps-redeliver.top/pay"
    assert [m for m, _ in f.calls] == ["HEAD", "HEAD", "HEAD"]     # three hops, then stop
    # a fourth redirect is not followed
    f = FakeFetcher({f"https://s.id/{i}": (301, f"https://s.id/{i + 1}") for i in range(10)})
    assert asyncio.run(expand("https://s.id/0", f)) == "https://s.id/3"


def test_expand_falls_back_to_get_without_body_when_head_is_refused():
    calls = []

    async def fetcher(method, url, timeout):
        calls.append(method)
        if method == "HEAD":
            return (405, None)
        return (302, "https://chase-verify.top/login")

    assert asyncio.run(expand("https://cutt.ly/q", fetcher)) == "https://chase-verify.top/login"
    assert calls[:2] == ["HEAD", "GET"]


def test_expand_stops_on_errors_loops_and_the_time_budget():
    assert asyncio.run(expand("https://bit.ly/dead", FakeFetcher({}))) == "https://bit.ly/dead"
    loop = FakeFetcher({"https://a.top/1": (301, "https://a.top/2"), "https://a.top/2": (301, "https://a.top/1")})
    assert asyncio.run(expand("https://a.top/1", loop)) == "https://a.top/2"
    slow = FakeFetcher({"https://bit.ly/s": (301, "https://bit.ly/t"), "https://bit.ly/t": (301, "https://bad.top/")}, slow=0.3)
    assert asyncio.run(expand("https://bit.ly/s", slow, budget=0.25)) == "https://bit.ly/t"   # out of time after one hop
    assert len(slow.calls) == 1
    # only web addresses are followed
    weird = FakeFetcher({"https://bit.ly/x": (302, "javascript:alert(1)")})
    assert asyncio.run(expand("https://bit.ly/x", weird)) == "https://bit.ly/x"


def test_expand_never_touches_private_or_local_addresses():
    f = FakeFetcher({"http://192.168.1.1/": (301, "http://evil.top/"), "http://bit.ly/a": (302, "http://127.0.0.1:8000/admin"),
                     "http://127.0.0.1:8000/admin": (301, "http://evil.top/")})
    assert asyncio.run(expand("http://192.168.1.1/", f)) == "http://192.168.1.1/"
    assert asyncio.run(expand("http://router.local/x", f)) == "http://router.local/x"
    assert asyncio.run(expand("bit.ly/a", f)) == "http://127.0.0.1:8000/admin"      # the hop is reported, not fetched
    assert f.calls == [("HEAD", "http://bit.ly/a")]


def test_is_shortener():
    assert is_shortener("bit.ly/abc") and is_shortener("https://www.tinyurl.com/x") and is_shortener("qrco.de/abc")
    assert not is_shortener("https://www.usps.com/track")


def test_qr_kind_expands_and_reports_the_real_destination():
    f = FakeFetcher({"https://qrco.de/park": (302, "https://paypal-secure-login.top/x"),
                     "http://qrco.de/park": (302, "https://paypal-secure-login.top/x"),
                     "https://paypal-secure-login.top/x": (200, None)})
    c = Checker(None, fetcher=f)
    v = asyncio.run(c.check("https://qrco.de/park", "qr"))
    assert v["kind"] == "qr" and v["expanded"] == "https://paypal-secure-login.top/x"
    # no site checker here, so the local link rules alone (brand look-alike + throwaway TLD) carry it
    assert v["score"] >= 40 and v["reasons"][0] == "The short link actually goes to paypal-secure-login.top"
    assert any("PayPal" in r or "Paypal" in r for r in v["reasons"])
    # a plain url kind does the same; a link that doesn't move has no `expanded`
    v = asyncio.run(c.check("qrco.de/park", "url"))
    assert v["kind"] == "url" and v["expanded"] == "https://paypal-secure-login.top/x"
    v = asyncio.run(Checker(None, fetcher=FakeFetcher({})).check("https://www.usps.com/track", "url"))
    assert "expanded" not in v and v["level"] == "looks_ok"


def test_shortener_inside_a_message_is_expanded_too():
    f = FakeFetcher({"https://bit.ly/3abc": (301, "http://usps-redeliver.top/pay")})
    c = Checker(None, fetcher=f)
    v = asyncio.run(c.check("USPS: your package is held. Reschedule within 24 hours at https://bit.ly/3abc"))
    assert v["expanded"] == "http://usps-redeliver.top/pay" and v["level"] == "scam_likely"
    # ordinary links in a message are not fetched (no surprise requests from the server)
    v = asyncio.run(c.check("Menu is at https://www.example.com/menu see you at 6"))
    assert not any("example.com" in u for _, u in f.calls) and v["level"] == "looks_ok"


# ---------------- new cues ----------------
def test_package_held_and_account_flagged():
    v = score_text("Your package is held at our facility. Confirm your address to release it.")
    assert "Package delivery problem" in v["reasons"]
    v = score_text("Your account has been flagged for suspicious activity. Review it now.")
    assert "Says your account was flagged or needs review" in v["reasons"] and v["category"] == "account_takeover"


def test_verify_within_deadline_and_click_to_confirm():
    v = score_text("Please verify your identity within 24 hours or your account will be closed.")
    assert "Demands you verify before a deadline" in v["reasons"] and v["score"] >= 40
    v = score_text("Click here to confirm your delivery details.")
    assert v["reasons"] == ["Asks you to tap a link to confirm"] and v["category"] == "phishing"
    v = score_text("Tap the link below to reschedule your delivery: usps-track-hold.top/x")
    assert "Asks you to tap a link to confirm" in v["reasons"]


def test_sender_spoofing():
    v = score_text("USPS: your package could not be delivered.", sender="usps.notice4471@gmail.com")
    assert "Says it's USPS but was sent from a personal email account" in v["reasons"] and v["score"] >= 45
    v = score_text("Your Amazon order has shipped.", sender="shipment-update@amazon.com")
    assert not any("Amazon" in r for r in v["reasons"]) and v["score"] == 0
    v = score_text("Chase: confirm your card.", sender="alerts@chase-secure-mail.com")
    assert "Says it's Chase but the sender's address is a different website" in v["reasons"]
    # the address can also sit inside the text (a forwarded email, a screenshot)
    v = score_text("From: paypal.billing@yahoo.com\nYour PayPal account is limited. Resolve now.")
    assert "Big-name sender on a free personal email account" in v["reasons"] and v["score"] >= 35


def test_bank_plus_link_plus_code_is_hard():
    v = score_text("Wells Fargo fraud team: a suspicious login was detected. Confirm at wellsfargo-alerts.top "
                   "and enter the 6-digit code we sent you.")
    assert v["hard"] and "A bank sending a link and asking for a code is never real" in v["reasons"] and v["score"] >= 70
    # a code alone from a bank with no link is just the code cue (still hard), not the combo
    v = score_text("Your Chase verification code is 482913. Don't share it.")
    assert "A bank sending a link and asking for a code is never real" not in v["reasons"]


def test_ordinary_messages_still_score_zero():
    for ok in ("Hey are we still on for dinner Sunday? I'll bring the pie",
               "Your package was delivered to the front door at 2:14 PM",
               "Reminder: dentist appointment Tuesday at 10. Reply C to confirm or call us to reschedule.",
               "Thanks for your payment of $42.10 to Huntsville Utilities."):
        assert score_text(ok)["score"] == 0, ok
