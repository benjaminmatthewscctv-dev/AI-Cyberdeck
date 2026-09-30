import pytest

from guardian.heuristics import analyze_hostname


@pytest.mark.parametrize("host", [
    "microsoft-support-alert.xyz", "paypal.com.account-verify.top", "windows-defender-call-now.live",
    "xn--pypal-4ve.com",
])
def test_obvious_scams_score_high(host):
    assert analyze_hostname(host).score >= 70


@pytest.mark.parametrize("host", [
    "google.com", "applebees.com", "officedepot.com", "login.microsoftonline.com", "amazon.co.uk",
    "bbc.co.uk", "strawberry.com", "paperchase.co.uk",
])
def test_ordinary_sites_score_low(host):
    assert analyze_hostname(host).score < 25


def test_brand_word_alone_is_grey_zone_not_block():
    a = analyze_hostname("autism-spectrum.org")
    assert 25 <= a.score < 70


def test_remote_tool_lookalike_is_categorised():
    assert analyze_hostname("anydesk-download.site").category == "remote_access"


def test_support_scam_category():
    assert analyze_hostname("microsoft-support-alert.xyz").category == "fake_support"


def test_government_refund_lure_reaches_strict_block():
    # Name alone lands in the grey zone; domain age and page inspection decide the rest.
    assert analyze_hostname("irs-refund-claim.com").score >= 50
