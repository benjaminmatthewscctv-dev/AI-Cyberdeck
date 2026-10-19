"""Windows launcher for the scheduled tasks. Scheduled tasks cannot set environment variables, so this
loads KEY=VALUE lines from an env file, points logging at a rotating file (pythonw has no console) and
runs the requested component from the right working directory.

    pythonw launch.py server   C:\\Users\\you\\AppData\\Local\\guardian-sentinel\\server.env
    pythonw launch.py sentinel C:\\Users\\you\\AppData\\Local\\guardian-sentinel
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                       # guardian-platform/


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"'))


def log_to(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if sys.stdout is None or sys.stderr is None:            # pythonw
        sink = open(path.with_suffix(".stdio.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or sink
        sys.stderr = sys.stderr or sink


def main(argv: list[str]) -> int:
    what = argv[0] if argv else ""
    if what == "server":
        env = Path(argv[1])
        # the admin panel's Settings and keys (guardian_addons/quicksetup.py) writes back to this exact file
        os.environ.setdefault("GUARDIAN_ENV_FILE", str(env.resolve()))
        load_env(env)
        install = env.parent
        log_to(install / "logs" / "server.log")
        os.chdir(ROOT / "guardian")
        sys.path.insert(0, str(ROOT / "guardian"))
        from guardian.main import main as run
        run()
        return 0
    if what == "sentinel":
        install = Path(argv[1])
        log_to(install / "logs" / "sentinel.log")
        os.chdir(ROOT / "agent")
        sys.path.insert(0, str(ROOT / "agent"))
        os.environ.setdefault("GUARDIAN_SRC", str(ROOT / "guardian"))
        from sentinel.__main__ import main as run
        return run(["run"]) or 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
