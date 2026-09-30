"""Offline analysis environment — the only place the private key lives."""
import os, sys
from pathlib import Path
_src = os.environ.get("GUARDIAN_SRC") or str(Path(__file__).resolve().parents[1] / "guardian")
if _src not in sys.path:
    sys.path.insert(0, _src)
