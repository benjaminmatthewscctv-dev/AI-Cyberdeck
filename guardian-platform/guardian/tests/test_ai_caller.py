"""Recordings and AI voice agents: quiet alone, serious when they run a scam script."""
from pathlib import Path

from guardian.guardian_addons import attackshape, cues
from guardian.guardian_addons.cues import CallState

DATA = Path(cues.__file__).parent / "data"


def _score(*lines):
    s = CallState()
    for line in lines:
        s.feed(line)
    return s


def test_ordinary_automated_calls_stay_clear():
    for line in ("this is an automated reminder from your pharmacy press one to confirm your refill",
                 "this is a recorded message from the school district classes start two hours late tomorrow",
                 "thank you for calling your call is important to us please stay on the line to speak with a representative",
                 "i'm a virtual assistant for the dental office would you like to confirm your appointment on tuesday",
                 "to be removed from our list press nine"):
        s = _score(line)
        assert s.level == "clear" and not s.combos, (line, s.score)
    # however many machine tells pile up, the signal alone never reaches "caution"
    s = _score("this is an automated message", "i am a virtual assistant", "press one", "as an ai i apologize for any confusion")
    assert set(s.hits) == {"automated_caller"} and s.score < 25


def test_machine_running_a_scam_script_is_danger():
    s = _score("this is an automated message from the social security administration", "press one to speak to an officer")
    assert "A recording or AI voice claiming to be the government" in s.combos and s.score >= 50
    s = _score("i am a virtual assistant from your bank's fraud team", "please read me the six digit code we sent you")
    assert s.level == "danger" and "A recording or AI voice asking for codes or passwords" in s.combos
    s = _score("i'm a real person not a robot", "you need to buy gift cards to settle this fine today")
    assert s.level == "danger" and "A recording or AI voice asking for gift cards, crypto or a wire" in s.combos


def test_word_for_word_repetition_is_a_machine_tell():
    line = "we are calling about the balance on your account today okay"
    s = _score(line)
    assert "automated_caller" not in s.hits
    new = s.feed(line.upper() + "!")                         # same words, different case and punctuation
    assert [c.evidence for c in new] == [cues.REPEAT_EVIDENCE]
    assert s.feed(line) == []                                # counted once
    assert "automated_caller" not in _score("yes okay", "yes okay", "yes okay").hits     # short answers repeat naturally


def test_robot_check_mark_combines_with_what_was_said():
    s = _score("you must pay with gift cards today")
    before = s.score
    new = s.mark("automated_caller", "did not answer a simple off-script question")
    assert {c.key for c in new} == {"automated_caller", "combo"} and s.score > before and s.level == "danger"
    assert s.mark("automated_caller", "did not answer a simple off-script question") == []
    assert s.mark("no_such_signal", "x") == []


def test_hold_message_is_not_secrecy_but_isolation_still_is():
    assert "secrecy" not in _score("please stay on the line to speak with a representative").hits
    assert "secrecy" in _score("stay on the line while you drive to the store").hits
    assert "secrecy" in _score("stay on the phone and do not tell the cashier").hits


def test_session_tag_and_corpora():
    assert "automated_caller" in attackshape.TAGS and attackshape._CUE_TO_TAG["automated_caller"] == "automated_caller"
    scam = (DATA / "tactics_scam.txt").read_text(encoding="utf-8").splitlines()[-5:]
    assert all(_score(l).score >= 50 for l in scam), [(_score(l).score, l) for l in scam]
