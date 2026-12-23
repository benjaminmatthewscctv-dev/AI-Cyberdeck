"""tools/rebrand.py: the rename reaches every place people read the name, and nothing else."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("rebrand", ROOT / "tools" / "rebrand.py")
rebrand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rebrand)


def test_rewrites_names_people_read():
    out, n = rebrand.rewrite('Text("Open Security Center to answer.")', "Security Center", "Harbor Watch")
    assert out == 'Text("Open Harbor Watch to answer.")' and n == 1
    # the name wrapped inside a string split over two lines
    src = 'fix("if this keeps happening, restart Security "\n    "Center on the home PC.")'
    out, n = rebrand.rewrite(src, "Security Center", "Harbor Watch")
    assert out == 'fix("if this keeps happening, restart "\n    "Harbor Watch on the home PC.")' and n == 1
    # ...and in a comment that wraps between the two words
    out, n = rebrand.rewrite("// their own app. Security\n// Center keeps one card", "Security Center", "Harbor Watch")
    assert out == "// their own app.\n// Harbor Watch keeps one card" and n == 1


def test_download_name_follows_but_identifiers_do_not():
    src = "\n".join(['$name = if ($a -eq "money") { "GuardianMoney" } else { "SecurityCenter" }',
                     "class SecurityCenterApp extends StatelessWidget {}",
                     'applicationId = "com.guardian.securitycenter"',
                     'UA = "GuardianSecurityCenter/1.0"',
                     "Future<String?> linkFromSecurityCenter(Api api) async {}"])
    out, n = rebrand.rewrite(src, "Security Center", "Harbor Watch")
    assert '"HarborWatch"' in out and n == 1
    for kept in ("class SecurityCenterApp", "com.guardian.securitycenter", "GuardianSecurityCenter/1.0", "linkFromSecurityCenter("):
        assert kept in out


def test_brand_file_matches_the_sources():
    import json
    brand = json.loads((ROOT / "brand.json").read_text(encoding="utf-8"))
    from guardian import brand as b
    assert b.names() == {k: brand[k] for k in ("platform", "security", "money")}
    for app in ("security", "money"):
        strings = (ROOT / "mobile/android/app/src" / app / "res/values/strings.xml").read_text(encoding="utf-8")
        assert f">{brand[app]}<" in strings
    dart = (ROOT / "mobile/lib/apps.dart").read_text(encoding="utf-8")
    assert f"'{brand['money']}'" in dart and f"'{brand['security']}'" in dart


def test_platform_word_only_where_people_read_it():
    src = ('msg = "Approved by Guardian."\nh = {"X-Guardian-Presence": tok, "User-Agent": "Guardian/0.1"}\n'
           'label = "Guardian/Evidence"\npath = r"D:\Guardian\sentinel"\nclass GuardianApps: pass\n'
           'GUARDIAN_APPS = 1\nlog = "guardian.features"\nask = "Ask Guardian: is it safe?"\n'
           "dart = 'Guardian\\'s helper'\n")
    out, n = rebrand.rewrite_word(src, "Guardian", "Harbor")
    assert n == 3
    assert '"Approved by Harbor."' in out and '"Ask Harbor: is it safe?"' in out and "'Harbor\\'s helper'" in out
    for kept in ("X-Guardian-Presence", '"Guardian/0.1"', '"Guardian/Evidence"', "\Guardian\sentinel", "GuardianApps",
                 "GUARDIAN_APPS", "guardian.features"):
        assert kept in out


def test_whole_family_rename_has_no_doubled_name():
    names = {"platform": "Guardian", "security": "Security Center", "money": "Guardian Money"}
    todo = [("platform", "Guardian", "Harbor"), ("security", "Security Center", "Harbor"),
            ("money", "Guardian Money", "Harbor Money")]
    text = "Open Guardian Security Center or Guardian Money. Security Center keeps Guardian on."
    for key, kind, old, new in rebrand.plan(todo, names):
        text, _ = (rebrand.rewrite_word if kind == "word" else rebrand.rewrite)(text, old, new)
    assert text == "Open Harbor or Harbor Money. Harbor keeps Harbor on."
