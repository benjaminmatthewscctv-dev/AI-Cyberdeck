#!/usr/bin/env python3
"""Rename an app everywhere people read its name. One command, reviewed as one git diff.

    python tools/rebrand.py --security "Harbor Watch"            # dry run: what would change, nothing written
    python tools/rebrand.py --security "Harbor Watch" --apply    # write it
    python tools/rebrand.py --money "Family Wallet" --apply
    python tools/rebrand.py --platform "Harbor" --security "Harbor" --money "Harbor Money" --apply   # the whole family
    python tools/rebrand.py --check                              # is every source in step with brand.json?

What it changes: the name in the phone apps (screens, notifications, the launcher label), the node (web pages,
notifications, messages), the browser extension, the PC agent, the deploy scripts, the docs and the tests, plus the
download file name ("SecurityCenter-0.3.0.apk" -> "HarborWatch-0.3.0.apk") and brand.json, which the node and
mobile/build.ps1 read.

What it never changes, on purpose:
  * app ids ("security", "money") and Android packages (com.guardian.securitycenter, com.guardian.money): a phone
    treats a new package as a different app, so the renamed app must keep its package to update in place;
  * code identifiers, method-channel names, the Dart package name, HTTP User-Agent strings, stored data;
  * corpus/ (scam examples are data), build output, and this file.

The platform name (--platform, "Guardian" at first) is one word that also lives inside protocol names, so it is
only rewritten where it stands alone as a word people read. Left as they are: HTTP headers (X-Guardian-Presence),
User-Agents and mail labels ("Guardian/0.1", "Guardian/Evidence"), install paths (D:\\Guardian\\sentinel), and every
identifier (GuardianApps, guardian_features, GUARDIAN_APPS, com.guardian.*). "<platform> <security app>" becomes the
security app's new name, so "Guardian Security Center" does not turn into "Harbor Harbor".

The security app may share the platform's name. While they share it, rename them together (both flags): the sources
cannot tell one from the other.

After --apply: run the tests (guardian: pytest tests; mobile: flutter test), then build and publish as usual.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "brand.json"
# where a name is something a person reads
SCOPES = ["guardian/guardian", "guardian/tests", "guardian/README.md", "mobile/lib", "mobile/test", "mobile/android/app/src",
          "mobile/build.ps1", "mobile/README.md", "extension", "agent", "deploy", "docs", "tools", "README.md"]
TEXT = {".py", ".dart", ".kt", ".kts", ".xml", ".html", ".js", ".json", ".webmanifest", ".css", ".md", ".ps1", ".sh",
        ".txt", ".yaml", ".yml", ".plist", ".swift", ".cmd", ".bat"}
SKIP_DIRS = {"build", ".dart_tool", "node_modules", "__pycache__", "corpus", "_metadata", ".git", ".gradle", "data", "venv"}
SKIP_FILES = {"rebrand.py", "test_rebrand_tool.py"}   # the tool's own tests use fixed example names
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 '&.-]{1,29}$")


def stem(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum())


def files():
    for scope in SCOPES:
        p = ROOT / scope
        if p.is_file():
            yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and f.suffix.lower() in TEXT and f.name not in SKIP_FILES \
                        and not (set(f.relative_to(ROOT).parts[:-1]) & SKIP_DIRS):
                    yield f


def read(f: Path) -> tuple[str, str] | None:
    """(text, newline) or None for a file that is not UTF-8 text."""
    try:
        raw = f.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text, ("\r\n" if b"\r\n" in raw else "\n")


def rewrite(text: str, old: str, new: str) -> tuple[str, int]:
    """The display name, and its no-spaces form where that is a quoted file-name stem (never an identifier)."""
    n = text.count(old)
    out = text.replace(old, new)
    # the name wrapped over two lines: inside a string split in two ("... restart Security " / "Center on ..."), or in
    # a comment that wraps between its words. The whole new name goes where the second part was.
    words = old.split(" ")
    for i in range(1, len(words)):
        left, right = re.escape(" ".join(words[:i])), re.escape(" ".join(words[i:]))
        in_string = re.compile(left + r""" ?(["']\s*\n\s*[fFrRbB]{0,2}["']) ?""" + right)
        in_comment = re.compile(r"[ \t]*" + left + r"[ \t]*(\n[ \t]*(?://[/!]?|#|\*|--|<!--)?[ \t]*)" + right)
        for pat in (in_string, in_comment):
            out, k = pat.subn(lambda m: m.group(1) + new, out)
            n += k
    o, s = stem(old), stem(new)
    if o != s and o != old:
        pat = re.compile(r"""(["'\\])""" + re.escape(o) + r"""(["'-])""")       # "SecurityCenter", Downloads\SecurityCenter-
        out, k = pat.subn(lambda m: m.group(1) + s + m.group(2), out)
        n += k
    return out, n


def rewrite_word(text: str, old: str, new: str) -> tuple[str, int]:
    """A one-word name (the platform) only where it is a word people read: not inside an identifier, a header
    (X-Guardian-...), a User-Agent or label (Guardian/...), a path (\\Guardian\\) or a dotted name."""
    pat = re.compile(r"(?<![A-Za-z0-9_\-/\\.$@])" + re.escape(old) + r"(?![A-Za-z0-9_\-/@]|\\(?!['\"])|\.[A-Za-z0-9])")
    return pat.subn(new, text)


def plan(todo: list[tuple[str, str, str]], names: dict[str, str]) -> list[tuple[str, str, str, str]]:
    """The rewrites in the order they must run: (key, kind, old, new). The "<platform> <security>" compound first."""
    by = {k: (old, new) for k, old, new in todo}
    steps = []
    if "platform" in by:
        p_old, p_new = by["platform"]
        s_old, s_new = by.get("security", (names["security"], names["security"]))
        steps.append(("platform", "phrase", f"{p_old} {s_old}", s_new if "security" in by else f"{p_new} {s_old}"))
    for k in ("money", "security"):
        if k in by:
            steps.append((k, "phrase", *by[k]))
    if "platform" in by:
        steps.append(("platform", "word", *by["platform"]))
    return steps


def main() -> int:
    ap = argparse.ArgumentParser(description="Rename an app everywhere people read its name.")
    ap.add_argument("--security", help="new name for the security app")
    ap.add_argument("--money", help="new name for the money app")
    ap.add_argument("--platform", help="new name for the platform (the node, extension, PC agent and messages)")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: only show them)")
    ap.add_argument("--check", action="store_true", help="exit 1 when brand.json and the sources disagree")
    a = ap.parse_args()
    brand = json.loads(BRAND.read_text(encoding="utf-8"))

    if a.check:
        # every app name in brand.json must be what the app's launcher label says
        problems = []
        for app in ("security", "money"):
            f = ROOT / "mobile/android/app/src" / app / "res/values/strings.xml"
            if f.exists() and f">{brand[app]}<" not in f.read_text(encoding="utf-8"):
                problems.append(f"{f.relative_to(ROOT)} does not say {brand[app]!r}")
        for pr in problems:
            print("mismatch:", pr)
        print("brand.json:", ", ".join(f"{k}={brand[k]!r}" for k in ("platform", "security", "money")))
        return 1 if problems else 0

    todo = [(k, brand[k], " ".join(v.split())) for k, v in
            (("platform", a.platform), ("security", a.security), ("money", a.money)) if v]
    if not todo:
        ap.error("give --platform, --security and/or --money (or --check)")
    names = {k: brand[k] for k in ("platform", "security", "money")}
    given = {k for k, _, _ in todo}
    if names["platform"] == names["security"] and len(given & {"platform", "security"}) == 1:
        print(f"The platform and the security app are both called {names['platform']!r}: rename them together "
              "(--platform and --security), the sources cannot tell them apart."); return 2
    if "platform" in given and "money" not in given and re.search(r"\b" + re.escape(names["platform"]) + r"\b", names["money"]):
        print(f"{names['money']!r} carries the platform's name: give --money too."); return 2
    after = {**names, **{k: new for k, _, new in todo}}
    for key, old, new in todo:
        if not NAME.match(new):
            print(f"{new!r}: use 2 to 30 letters, digits and spaces."); return 2
        if new == old:
            print(f"{key} is already called {old!r}."); return 2
        if key == "platform" and " " in new:
            print("The platform name is one word."); return 2
        # two apps may not share a name; the security app may share the platform's
        clash = [k for k, v in after.items() if k != key and {k, key} != {"platform", "security"}
                 and (v.lower() == new.lower() or stem(v).lower() == stem(new).lower())]
        if clash:
            print(f"{new!r} would also be the name of: {', '.join(clash)}."); return 2
    steps = plan(todo, names)
    news = sorted({new for _, _, new in todo})
    changed, hits, taken = [], {k: 0 for k in given}, {}
    for f in files():
        got = read(f)
        if got is None:
            continue
        text, _ = got
        # a name that already appears in the sources could not be told apart from the app's name at the next rename
        for new in news:
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(new) + r"(?![A-Za-z0-9])", text):
                taken.setdefault(new, f)
        out, total = text, 0
        for key, kind, old, new in steps:
            out, n = (rewrite_word if kind == "word" else rewrite)(out, old, new)
            hits[key] += n
            total += n
        if out != text:
            changed.append((f, total, out))
    if taken:                                                     # checked before a single file is written
        for new, f in taken.items():
            print(f"{new!r} already appears in the sources, e.g. {f.relative_to(ROOT)}.")
        print("Pick names the sources do not use yet. Nothing was written.")
        return 2
    if a.apply:
        for f, _, out in changed:
            f.write_bytes(out.encode("utf-8"))                    # bytes: the file's own line endings are kept as they were
    for key, old, new in todo:
        print(f"{key}: {old!r} -> {new!r}: {hits[key]} places" + ("" if a.apply else " (dry run)"))
    print(f"{len(changed)} files")
    for f, n, _ in sorted(changed, key=lambda x: -x[1])[:12]:
        print(f"  {n:4d}  {f.relative_to(ROOT)}")
    if len(changed) > 12:
        print(f"        ... and {len(changed) - 12} more files")
    if a.apply:
        for key, _, new in todo:
            brand[key] = new
        BRAND.write_text(json.dumps(brand, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print("brand.json updated. Next: run the tests, then mobile/build.ps1 and publish.")
    else:
        print("Nothing was written. Add --apply to rename.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
