#!/usr/bin/env python3
"""Rotate Security Center secrets that CAN be rotated safely, and print exactly what changed.

What this rotates:
  * the admin password          -> a new value is written to DATA_DIR/admin_password.txt (0600). The value is
                                   NEVER printed; only the fact that it changed and where to read it.
  * peer pull tokens            -> every token another node uses to pull from this one (the peer_tokens table
                                   in guardian.db) is revoked, so a leaked peer token stops working. Re-issue
                                   fresh ones from the admin panel afterwards.
  * partner key (BANK_PARTNER_KEYS) -> a fresh `id:secret` is generated and PRINTED for you to paste into
                                   server.env, because this script never edits server.env.

What this does NOT touch, on purpose:
  * CALLER_SALT  -- rotating it would orphan every hashed caller number and report. It cannot be rotated
                    without re-hashing, so it is left alone (documented in the build contract).
  * SESSION_SECRET, the analysis key, Stripe keys, DNS/feeds -- out of scope here.

Usage (on the home PC):
    python tools/rotate_secrets.py --dry-run                 # show what would change, change nothing
    python tools/rotate_secrets.py --apply                   # actually rotate
    python tools/rotate_secrets.py --apply --data-dir E:\\Guardian\\sentinel\\data
    python tools/rotate_secrets.py --apply --only admin      # just the admin password  (admin|peers|partner)
Nothing is changed unless --apply is given.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sqlite3
import sys
from pathlib import Path

# the live install sits on the same drive as this checkout (<drive>:\Guardian\sentinel)
DEFAULT_DATA_DIR = os.environ.get("DATA_DIR") or (Path(__file__).resolve().drive + r"\Guardian\sentinel\data")


def rotate_admin_password(data_dir: Path, apply: bool) -> str:
    """Write a fresh admin password to admin_password.txt (0600). Returns a status line (never the value)."""
    if os.environ.get("ADMIN_PASSWORD"):
        return ("admin password: set via the ADMIN_PASSWORD environment variable (server.env), not a file; "
                "change it there — this script will not edit server.env.")
    path = data_dir / "admin_password.txt"
    if not apply:
        return f"admin password: WOULD rotate (write a new value to {path})"
    new = secrets.token_urlsafe(15)
    path.write_text(new)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    del new                                                      # do not keep it around; never print it
    return f"admin password: ROTATED (new value saved to {path}; it was not printed)"


def rotate_peer_tokens(data_dir: Path, apply: bool) -> str:
    db = data_dir / "guardian.db"
    if not db.exists():
        return f"peer tokens: no database at {db}; nothing to do"
    conn = sqlite3.connect(str(db))
    try:
        have = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='peer_tokens'").fetchone()
        if not have:
            return "peer tokens: no peer_tokens table yet; nothing to do"
        n = conn.execute("SELECT COUNT(*) FROM peer_tokens WHERE revoked=0").fetchone()[0]
        if not apply:
            return f"peer tokens: WOULD revoke {n} active peer pull token(s)"
        conn.execute("UPDATE peer_tokens SET revoked=1 WHERE revoked=0")
        conn.commit()
        return f"peer tokens: REVOKED {n} peer pull token(s); re-issue new ones from the admin panel"
    finally:
        conn.close()


def rotate_partner_key(apply: bool) -> str:
    """Partner keys live in server.env (BANK_PARTNER_KEYS = comma-separated id:secret). This script cannot
    edit server.env, so it prints a freshly generated id:secret for you to paste in."""
    new_id = "partner_" + secrets.token_hex(4)
    new_secret = secrets.token_urlsafe(32)
    verb = "Set" if apply else "WOULD set"
    return (f"partner key: {verb} BANK_PARTNER_KEYS in server.env to a fresh value. Suggested new entry:\n"
            f"    BANK_PARTNER_KEYS={new_id}:{new_secret}\n"
            "    (this script does not edit server.env; paste it in and restart Security Center)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Rotate Security Center secrets (admin password, peer tokens, partner key).")
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="DATA_DIR (default: %(default)s)")
    ap.add_argument("--apply", action="store_true", help="actually rotate (otherwise a dry run)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, change nothing (the default)")
    ap.add_argument("--only", choices=("admin", "peers", "partner"), help="rotate just one thing")
    args = ap.parse_args(argv)
    apply = args.apply and not args.dry_run
    data_dir = Path(args.data_dir)
    if apply and not data_dir.exists():
        print(f"data dir not found: {data_dir}", file=sys.stderr)
        return 2

    which = (args.only,) if args.only else ("admin", "peers", "partner")
    print("Security Center secret rotation" + ("" if apply else "  (dry run — nothing changed; pass --apply to apply)"))
    print("-" * 70)
    changed = []
    if "admin" in which:
        changed.append(rotate_admin_password(data_dir, apply))
    if "peers" in which:
        changed.append(rotate_peer_tokens(data_dir, apply))
    if "partner" in which:
        changed.append(rotate_partner_key(apply))
    for line in changed:
        print("- " + line)
    print("-" * 70)
    print("Done." if apply else "Dry run complete. Re-run with --apply to make these changes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
