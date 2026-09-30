"""Guardian desktop sentinel — baseline learning, hard-rule capture, sealed push."""
import os
import sys
from pathlib import Path

# The agent reuses the server's redaction / attack-shape / sealing code so the two never drift.
_src = os.environ.get("GUARDIAN_SRC") or str(Path(__file__).resolve().parents[2] / "guardian")
if _src not in sys.path:
    sys.path.insert(0, _src)
