"""recovery.py: the estate, deed-fraud and sextortion playbooks (#20, #26)."""
from guardian.guardian_features import recovery
from guardian.guardian_features.store import Store


def test_new_playbooks_are_offered_and_build():
    ids = {o["id"] for o in recovery.options()}
    assert {"estate_scams", "deed_fraud", "sextortion"} <= ids
    for pid, steps in recovery.PLAYBOOKS.items():
        for s in steps[1]:
            assert s in recovery.STEPS, (pid, s)
    store = Store(":memory:")
    est = recovery.build(store, "moms-phone", ["estate_scams"])
    titles = [s["title"] for s in est["steps"]]
    assert titles[0].startswith("Don't pay any 'estate fee'") and any("credit bureaus" in t for t in titles) and any("Social Security" in t for t in titles)
    assert any("obituary" in (s["title"] + s["detail"]).lower() for s in est["steps"]) and "Tell someone you trust" in titles
    deed = recovery.build(store, "moms-phone", ["deed_fraud"])
    assert deed["steps"][0]["id"] == "deed_property_alert" and "Madison County" in deed["steps"][0]["detail"]
    assert "property fraud alert" in deed["steps"][0]["detail"] and deed["steps"][0]["urgent"]
    both = recovery.build(store, "moms-phone", ["estate_scams", "deed_fraud"])
    assert both["plan"] == "deed_fraud,estate_scams" and len(both["steps"]) == len({s["id"] for s in both["steps"]})


def test_sextortion_playbook_speaks_to_a_frightened_teenager():
    store = Store(":memory:")
    p = recovery.build(store, "teens-phone", ["sextortion"])
    assert p["tone"] == "teen" and p["opening"].startswith("Take a breath")
    ids = [s["id"] for s in p["steps"]]
    assert ids[0] == "sx_not_your_fault" and ids[1:3] == ["sx_dont_pay", "sx_dont_delete"]
    text = " ".join(s["title"] + " " + s["detail"] for s in p["steps"])
    for must in ("not your fault", "Don't pay", "Don't delete", "Screenshot", "takeitdown.ncmec.org", "report", "tips.fbi.gov",
                 "1-800-CALL-FBI", "one adult you trust", "Guardian circle", "988"):
        assert must in text, must
    assert "AARP" not in text and "tell_someone" not in ids and "watch_recovery_scams" not in ids     # the adult voice stays out
    assert not any(w in text.lower() for w in ("stupid", "should have", "your mistake"))
    # steps tick off like any other plan; mixed with an adult playbook the generic steps come back
    assert recovery.mark(store, "teens-phone", "sextortion", "sx_dont_pay")["remaining"] == len(ids) - 1
    mixed = recovery.build(store, "teens-phone", ["sextortion", "paid_gift_card"])
    assert "tell_someone" in [s["id"] for s in mixed["steps"]] and "tone" not in mixed
