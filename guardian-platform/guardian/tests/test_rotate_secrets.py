"""tools/rotate_secrets.py: dry-run changes nothing; --apply rotates the admin password and revokes peer
tokens and never prints the admin password."""
import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # guardian-platform/
SPEC = importlib.util.spec_from_file_location("rotate_secrets", ROOT / "tools" / "rotate_secrets.py")
rotate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rotate)


def _setup(tmp_path):
    (tmp_path / "admin_password.txt").write_text("original-password")
    conn = sqlite3.connect(str(tmp_path / "guardian.db"))
    conn.execute("CREATE TABLE peer_tokens (id INTEGER PRIMARY KEY, name TEXT, token_hash TEXT, "
                 "created_at REAL, last_seen REAL, revoked INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO peer_tokens(name, token_hash, created_at, revoked) VALUES ('b','h',0,0)")
    conn.commit()
    conn.close()


def test_dry_run_changes_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    _setup(tmp_path)
    rotate.main(["--dry-run", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "WOULD" in out and "dry run" in out.lower()
    assert (tmp_path / "admin_password.txt").read_text() == "original-password"
    conn = sqlite3.connect(str(tmp_path / "guardian.db"))
    assert conn.execute("SELECT COUNT(*) FROM peer_tokens WHERE revoked=0").fetchone()[0] == 1
    conn.close()


def test_apply_rotates_and_never_prints_password(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    _setup(tmp_path)
    rotate.main(["--apply", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    new_pw = (tmp_path / "admin_password.txt").read_text()
    assert new_pw != "original-password" and len(new_pw) > 8          # rotated
    assert new_pw not in out and "ROTATED" in out                     # value never printed
    conn = sqlite3.connect(str(tmp_path / "guardian.db"))
    assert conn.execute("SELECT COUNT(*) FROM peer_tokens WHERE revoked=0").fetchone()[0] == 0   # all revoked
    conn.close()
    assert "BANK_PARTNER_KEYS=" in out                                # a fresh partner key is suggested


def test_env_admin_password_is_not_rotated_in_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "from-env")
    _setup(tmp_path)
    rotate.main(["--apply", "--only", "admin", "--data-dir", str(tmp_path)])
    assert (tmp_path / "admin_password.txt").read_text() == "original-password"   # env mode: file untouched
    assert "environment variable" in capsys.readouterr().out
