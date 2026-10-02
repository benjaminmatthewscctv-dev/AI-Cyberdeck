"""Written scams (texts, chat apps): the wording cue, and that every engine copy carries it."""
from pathlib import Path

from guardian.guardian_addons import attackshape
from guardian.guardian_addons.cues import SIGNALS, CallState

MOBILE = Path(__file__).resolve().parents[2] / "mobile"


def _s(text):
    s = CallState()
    s.feed(text)
    return s


def test_scam_texts_are_flagged_and_ordinary_ones_are_not():
    assert _s("USPS: your package is on hold due to an unpaid fee. Click the link to reschedule delivery").score >= 25
    assert _s("Your account has been locked due to unusual activity. Verify your identity now").score >= 50
    assert _s("Final notice: you have an unpaid toll. Pay now to avoid a late fee").score >= 25
    for ok in ("Your package was delivered to the front door",
               "Hey are we still on for lunch? I'll send the link to the menu",
               "Chase: unusual activity on your card ending 1234. Reply YES if this was you"):  # one hit alone stays clear
        assert _s(ok).level == "clear", ok
    # a delivered sign-in code trips only the credential cue; MessageWatch.kt ignores a message with that cue alone
    assert sorted(_s("Your verification code is 482913").hits) == ["credential_request"]


def test_every_copy_of_the_engine_has_every_signal():
    keys = [s.key for s in SIGNALS]
    assert "message_lure" in keys and all(k in attackshape._CUE_TO_TAG for k in keys)
    dart = (MOBILE / "lib" / "cues.dart").read_text(encoding="utf-8")
    kotlin = (MOBILE / "android/app/src/main/kotlin/com/guardian/securitycenter/Cues.kt").read_text(encoding="utf-8")
    for k in keys:                       # regenerate with mobile/tools/gen_cues_dart.py and gen_cues_kotlin.py
        assert f'Signal("{k}"' in dart, f"cues.dart is stale: {k}"
        assert f'Signal("{k}"' in kotlin, f"Cues.kt is stale: {k}"
