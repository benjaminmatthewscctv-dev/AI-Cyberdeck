from guardian.content import analyze_html

SCAREWARE_PAGE = """
<html><head><title>Windows Defender Security Center</title>
<script>document.documentElement.requestFullscreen(); window.onbeforeunload=()=>'x';
document.oncontextmenu=()=>false;</script></head>
<body><h1>Access to this PC has been blocked for security reasons</h1>
<p>Your computer has been locked. Virus detected: Trojan Spyware. Do not restart your computer.</p>
<p>Call Microsoft Support toll-free: <a href="tel:+18885551234">(888) 555-1234</a></p>
<a href="/files/AnyDesk.exe">Download support tool</a></body></html>
"""

PHISH_PAGE = """
<html><head><title>Sign in to your PayPal account</title></head><body>
<form><input type="email" name="email"><input type="password" name="pass">
<input name="cardnumber" placeholder="Card number"><input name="cvv"></form></body></html>
"""

GIFT_CARD_PAGE = """<html><body><h2>Refund Department</h2>
<p>You were overpaid. To return the overpayment, purchase a Google Play card or use a Bitcoin ATM.</p>
</body></html>"""

BLOG_PAGE = """<html><head><title>Grandma's Garden</title></head><body>
<p>Tomatoes did well this year. Call me at (256) 555-0199 if you want seeds!</p></body></html>"""


def test_tech_support_scam_detected():
    r = analyze_html(SCAREWARE_PAGE, "win-alert-help.xyz")
    assert r.score >= 70
    assert r.category == "remote_access"
    assert r.features["browser_lock_scripts"]


def test_credential_phish_detected():
    r = analyze_html(PHISH_PAGE, "paypal-verify-now.top")
    assert r.category == "credential_harvest"
    assert r.score >= 60


def test_gift_card_scam_detected():
    r = analyze_html(GIFT_CARD_PAGE, "refund-help-desk.online")
    assert r.category == "payment_scam"


def test_normal_page_with_phone_number_is_fine():
    r = analyze_html(BLOG_PAGE, "grandmasgarden.net")
    assert r.score < 25
    assert r.category is None


def test_malformed_html_does_not_crash():
    analyze_html("<html><<<script>unterminated", "x.com")


async def test_scanner_refuses_private_addresses():
    import httpx
    from guardian.content import inspect
    async with httpx.AsyncClient() as client:
        r = await inspect(client, "localhost", timeout=2)
    assert not r.fetched and "private" in r.error
