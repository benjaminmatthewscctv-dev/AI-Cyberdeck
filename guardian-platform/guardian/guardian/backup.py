"""A dated copy of the database once a day, the last seven kept.

It guards against a corrupted or half-written database (a power cut on the Pi, a bad migration), on the same
disk. It is not an off-site backup: the other node holding the replicated lists, tokens and roles is the
protection against losing a whole machine.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

KEEP = 7


def backup_db(conn: sqlite3.Connection, directory: Path, keep: int = KEEP) -> Path | None:
    """Returns the new file, or None when today's copy already exists."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"guardian-{time.strftime('%Y%m%d')}.db"
    if target.exists():
        return None
    tmp = target.with_suffix(".tmp")
    dst = sqlite3.connect(tmp)
    try:
        conn.backup(dst)                      # consistent even while the server is writing
    finally:
        dst.close()
    tmp.replace(target)
    for old in sorted(directory.glob("guardian-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    return target
