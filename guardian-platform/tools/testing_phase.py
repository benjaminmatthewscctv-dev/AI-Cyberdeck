"""Testing-phase allowances: list them, and refuse to package while any is switched on.

During the testing phase the deck (Pi 5 "deckhub") and this PC run over Tailscale from wherever they
are, phones link over plain HTTP, and nodes exchange knowledge over the tailnet. Every place in the tree
that permits that is tagged with the literal marker  [TESTING-PHASE]  in a comment, and all of them hang
off one switch per component:

    server      TESTING_PHASE=1 in the env file          (config.py: Tailscale clients, http:// peers, banner)
    sentinel    `python -m sentinel link --testing-phase` (config.json: plain-http server)
    extension   const TESTING_PHASE in options.js       (plain-http server on private/Tailscale addresses)
    app         --dart-define=TESTING_PHASE / gradle -PTESTING_PHASE (cleartext HTTP, http:// link codes)

    python tools/testing_phase.py            list every marker with its file and line
    python tools/testing_phase.py --check    exit 1 if a shipped default still enables the testing phase
                                             (deploy/sign-release.sh runs this before packaging)

Removing the testing phase for production is therefore: flip the switches to off (the checker proves
it), or delete the marked blocks outright. Nothing else in the tree depends on them.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = "[TESTING-PHASE]"
LICENSE_MARKER = "[LICENSE-REVIEW]"     # sources fine for personal use that need a data agreement before sale
SKIP_DIRS = {".git", "build", ".dart_tool", "__pycache__", "node_modules", ".gradle", "runs"}
EXTS = {".py", ".js", ".dart", ".kt", ".kts", ".xml", ".ps1", ".sh", ".env", ".example", ".yaml", ".yml", ".html", ".md", ".txt", ".service", ".template"}

# Shipped defaults that must be OFF before packaging: (file, regex that must match, what it means)
PRODUCTION_DEFAULTS = [
    ("extension/options.js", r"^const TESTING_PHASE = false;", "extension accepts http:// only for localhost"),
    ("mobile/android/app/build.gradle.kts", r'findProperty\("TESTING_PHASE"\) \?: "false"', "app manifest defaults to no cleartext HTTP"),
    ("mobile/android/app/build.gradle.kts", r'else "@xml/network_security_production"',
     "a production build gets the production network security config"),
    ("mobile/android/app/src/main/res/xml/network_security_production.xml", r'<base-config cleartextTrafficPermitted="false">',
     "production network config refuses plain HTTP except the tunnel address and loopback"),
    ("mobile/lib/testing_phase.dart", r"defaultValue: false", "app refuses http:// link codes by default"),
    ("deploy/guardian.env.example", r"^TESTING_PHASE=0", "VPS env example has the testing phase off"),
    ("guardian/.env.example", r"^TESTING_PHASE=0", "core env example has the testing phase off"),
    ("guardian/.env.example", r"^WATCH_COMMUNITY=0", "community forums (Reddit) off until a data agreement exists"),
]


def markers() -> list[tuple[Path, int, str]]:
    out = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or p.suffix not in EXTS or any(d in p.parts for d in SKIP_DIRS) or p == Path(__file__):
            continue
        try:
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if MARKER in line or LICENSE_MARKER in line:
                    out.append((p, n, line.strip()))
        except OSError:
            continue
    return out


def check() -> list[str]:
    problems = []
    for rel, pattern, meaning in PRODUCTION_DEFAULTS:
        p = ROOT / rel
        if not p.exists():
            problems.append(f"{rel}: missing (expected: {meaning})")
            continue
        if not re.search(pattern, p.read_text(encoding="utf-8", errors="replace"), re.M):
            problems.append(f"{rel}: testing phase still on (expected: {meaning})")
    return problems


def main(argv: list[str]) -> int:
    found = markers()
    if "--check" in argv:
        problems = check()
        for pr in problems:
            print("NOT PRODUCTION-READY:", pr)
        print(f"{len(found)} testing-phase markers in the tree; {len(problems)} shipped default(s) still on")
        return 1 if problems else 0
    for p, n, line in found:
        print(f"{p.relative_to(ROOT).as_posix()}:{n}: {line[:140]}")
    print(f"\n{len(found)} marker(s). Run with --check before packaging.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
