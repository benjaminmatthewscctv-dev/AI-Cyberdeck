"""Nightly copies of every database in DATA_DIR, and putting one back.

Every *.db under DATA_DIR (guardian.db, features.db, and any a module adds later; the backup folder itself is
skipped) is copied with SQLite's online backup API, so the copy is consistent while the server keeps writing.
Each copy is checked (PRAGMA quick_check) before it counts, and is a single self-contained file.

    BACKUP_DIR\\daily\\2026-11-08\\guardian.db, features.db, MANIFEST.json     the newest BACKUP_KEEP_DAILY (14)
    BACKUP_DIR\\weekly\\2026-W45\\...                                           the newest BACKUP_KEEP_WEEKLY (8)
    BACKUP_DIR\\last_backup.json                                                what Quick setup shows

BACKUP_DIR defaults to DATA_DIR\\backups. The server makes the night's copy at BACKUP_HOUR (default 3, local time)
or at the first hourly check after it, and at start-up when the newest good copy is more than a day old. The
first copy of each ISO week is also kept as that week's weekly copy. This guards against a corrupted or
half-written database and a bad change, on the same disk; against losing the disk, copy BACKUP_DIR elsewhere
(or point BACKUP_DIR at another drive). The key files next to the databases (session.key, exposure_ids.key,
app_signing.key, ...) are not copied here: keep them with any off-machine copy of the backups.

From the command line (the venv python, run from the guardian folder; DATA_DIR from the environment or --data-dir):

    python -m guardian.backup --data-dir E:\\Guardian\\sentinel\\data list
    python -m guardian.backup --data-dir E:\\Guardian\\sentinel\\data now
    python -m guardian.backup --data-dir E:\\Guardian\\sentinel\\data restore 2026-11-08   (or 2026-W45, or a folder)

Restore refuses while something answers on API_PORT (stop the guardian-server task first). Every database it
replaces is kept beside it as <name>.db.pre-restore-<time> (its -wal / -shm files too). All copies in the
backup are checked before anything is replaced.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path

KEEP = 7                       # backup_db (the older single-file copy) keeps a week
KEEP_DAILY = 14
KEEP_WEEKLY = 8
STATUS_FILE = "last_backup.json"
SQLITE_MAGIC = b"SQLite format 3\x00"


def backup_db(conn: sqlite3.Connection, directory: Path, keep: int = KEEP) -> Path | None:
    """One dated copy of one open database (the older API, kept for its callers). Returns the new file, or None
    when today's copy already exists."""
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


# ---------------------------------------------------------------- settings
def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def backup_dir(data_dir: Path) -> Path:
    raw = os.environ.get("BACKUP_DIR", "").strip()
    return Path(raw) if raw else Path(data_dir) / "backups"


def keep_daily() -> int:
    return max(1, _int_env("BACKUP_KEEP_DAILY", KEEP_DAILY))


def keep_weekly() -> int:
    return max(0, _int_env("BACKUP_KEEP_WEEKLY", KEEP_WEEKLY))


def backup_hour() -> int:
    return min(23, max(0, _int_env("BACKUP_HOUR", 3)))


# ---------------------------------------------------------------- making copies
def databases(data_dir: Path, dest: Path | None = None) -> list[Path]:
    """Every SQLite database (*.db) under DATA_DIR, outside the backup folder."""
    data_dir = Path(data_dir).resolve()
    skip = {(data_dir / "backups").resolve()}
    if dest:
        skip.add(Path(dest).resolve())
    out = []
    for p in sorted(data_dir.rglob("*.db")):
        rp = p.resolve()
        if not p.is_file() or any(rp == s or s in rp.parents for s in skip):
            continue
        try:
            with open(p, "rb") as f:
                if f.read(16) != SQLITE_MAGIC:
                    continue
        except OSError:
            continue
        out.append(p)
    return out


def _copy_one(src: Path, target: Path) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)
    s = sqlite3.connect(src, timeout=30)
    d = sqlite3.connect(tmp)
    try:
        s.backup(d, pages=4096, sleep=0.005)          # in steps, so the server's writers are not held up
        d.execute("PRAGMA journal_mode=DELETE")        # one self-contained file, no -wal beside it
        ok = d.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        d.close()
        s.close()
    if not ok:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{src.name}: the copy failed its integrity check")
    tmp.replace(target)
    return {"name": target.name, "bytes": target.stat().st_size}


def _prune(folder: Path, keep: int) -> None:
    if not folder.is_dir():
        return
    for stale in folder.glob("*.partial"):
        shutil.rmtree(stale, ignore_errors=True)
    snaps = sorted(p for p in folder.iterdir() if p.is_dir())
    for old in (snaps[:-keep] if keep else snaps):
        shutil.rmtree(old, ignore_errors=True)


def list_snapshots(dest: Path) -> dict:
    out = {}
    for kind in ("daily", "weekly"):
        folder = Path(dest) / kind
        out[kind] = (sorted(p.name for p in folder.iterdir() if p.is_dir() and not p.name.endswith(".partial"))
                     if folder.is_dir() else [])
    return out


def _read_status(dest: Path) -> dict:
    try:
        return json.loads((Path(dest) / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_backup(data_dir: Path, dest: Path | None = None, now: dt.datetime | None = None,
               daily: int | None = None, weekly: int | None = None) -> dict:
    """Make today's copy of every database (replacing an earlier one from today), keep the week's first as the
    weekly copy, prune. Returns the status also written to last_backup.json. A failed copy is reported in it,
    never raised."""
    data_dir = Path(data_dir)
    dest = Path(dest) if dest else backup_dir(data_dir)
    now = now or dt.datetime.now()
    daily = keep_daily() if daily is None else daily
    weekly = keep_weekly() if weekly is None else weekly
    day = now.strftime("%Y-%m-%d")
    year, week, _ = now.isocalendar()
    week_name = f"{year}-W{week:02d}"
    status: dict = {"ts": time.time(), "day": day, "ok": False, "dir": str(dest), "files": [], "error": None}
    try:
        work = dest / "daily" / (day + ".partial")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        dbs = databases(data_dir, dest)
        if not dbs:
            raise RuntimeError("no databases found in the data folder")
        for src in dbs:
            rel = src.resolve().relative_to(data_dir.resolve())
            status["files"].append({**_copy_one(src, work / rel), "name": str(rel)})
        (work / "MANIFEST.json").write_text(json.dumps({"made": status["ts"], "day": day, "files": status["files"]},
                                                       indent=1), encoding="utf-8")
        final = dest / "daily" / day
        if final.exists():
            shutil.rmtree(final)
        work.replace(final)
        status["ok"] = True
        wk = dest / "weekly" / week_name
        if weekly and not wk.exists():
            part = dest / "weekly" / (week_name + ".partial")
            shutil.rmtree(part, ignore_errors=True)
            shutil.copytree(final, part)
            part.replace(wk)
        _prune(dest / "daily", daily)
        _prune(dest / "weekly", weekly)
        cutoff = time.time() - daily * 86400                # the older single-file copies (guardian-YYYYMMDD.db)
        for old in dest.glob("guardian-*.db"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
    except Exception as exc:   # noqa: BLE001 - a failed night is reported, never fatal
        status["error"] = f"{type(exc).__name__}: {exc}"[:300]
    snaps = list_snapshots(dest)
    status["daily"], status["weekly"] = snaps["daily"], snaps["weekly"]
    prev = _read_status(dest)
    status["last_ok"] = status["ts"] if status["ok"] else prev.get("last_ok")
    try:
        dest.mkdir(parents=True, exist_ok=True)
        tmp = dest / (STATUS_FILE + ".tmp")
        tmp.write_text(json.dumps(status, indent=1), encoding="utf-8")
        tmp.replace(dest / STATUS_FILE)
    except OSError:
        pass
    return status


def backup_status(data_dir: Path) -> dict:
    """For Quick setup and the admin health view: when the last good copy was made and how many are kept.
    Names, counts and times only."""
    dest = backup_dir(Path(data_dir))
    st = _read_status(dest)
    snaps = list_snapshots(dest)
    return {"dir": str(dest), "last_ok": st.get("last_ok"), "last_try": st.get("ts"),
            "last_error": None if st.get("ok", True) else st.get("error"),
            "daily": len(snaps["daily"]), "weekly": len(snaps["weekly"]),
            "newest": snaps["daily"][-1] if snaps["daily"] else None,
            "keep_daily": keep_daily(), "keep_weekly": keep_weekly(), "hour": backup_hour()}


def due(data_dir: Path, now: dt.datetime | None = None, at_start: bool = False) -> bool:
    """Tonight's copy is due when none was made today and it is past BACKUP_HOUR. At start-up: when the newest
    good copy is more than a day old, or there is none."""
    now = now or dt.datetime.now()
    st = backup_status(data_dir)
    last = st["last_ok"]
    if at_start:
        return not last or now.timestamp() - float(last) > 86400
    made_today = bool(last) and dt.datetime.fromtimestamp(float(last)).date() == now.date()
    return not made_today and now.hour >= backup_hour()


# ---------------------------------------------------------------- restore
def server_running(port: int | None = None) -> bool:
    port = port or _int_env("API_PORT", 8080)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def resolve_snapshot(dest: Path, name: str) -> Path:
    for kind in ("daily", "weekly"):
        cand = Path(dest) / kind / name
        if cand.is_dir():
            return cand
    p = Path(name)
    if p.is_dir():
        return p
    raise FileNotFoundError(f"No backup called {name} in {dest} (see: python -m guardian.backup list)")


def restore(data_dir: Path, snapshot: Path, stamp: str | None = None) -> list[str]:
    """Put every database of a snapshot back into DATA_DIR (the server must be stopped). Returns what was put back."""
    data_dir, snapshot = Path(data_dir), Path(snapshot)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    copies = [p for p in sorted(snapshot.rglob("*.db")) if p.is_file()]
    if not copies:
        raise FileNotFoundError(f"{snapshot} holds no databases")
    for c in copies:                                         # check every copy before touching anything
        con = sqlite3.connect(c)
        try:
            if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError(f"{c.name} in the backup is damaged; nothing was restored")
        finally:
            con.close()
    done = []
    for c in copies:
        rel = c.relative_to(snapshot)
        target = data_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            cur = Path(str(target) + suffix)
            if cur.exists():
                cur.replace(Path(f"{target}{suffix}.pre-restore-{stamp}"))
        src = sqlite3.connect(c)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        done.append(str(rel))
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m guardian.backup", description="Guardian database copies")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", ""), help="Guardian's data folder (DATA_DIR)")
    ap.add_argument("--backup-dir", default="", help="where the copies are (BACKUP_DIR, default DATA_DIR\\backups)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show the copies")
    sub.add_parser("now", help="make today's copy now")
    r = sub.add_parser("restore", help="put a copy back (stop Guardian first)")
    r.add_argument("name", help="a day (2026-11-08), a week (2026-W45) or a folder")
    r.add_argument("--force", action="store_true", help="restore even though something answers on API_PORT")
    a = ap.parse_args(argv)
    if not a.data_dir:
        print("Set DATA_DIR or pass --data-dir (for example E:\\Guardian\\sentinel\\data).", file=sys.stderr)
        return 2
    data_dir = Path(a.data_dir)
    dest = Path(a.backup_dir) if a.backup_dir else backup_dir(data_dir)
    if a.cmd == "list":
        snaps = list_snapshots(dest)
        print(f"Backups in {dest}")
        for kind in ("daily", "weekly"):
            print(f"  {kind}: {', '.join(snaps[kind]) or 'none'}")
        last = _read_status(dest).get("last_ok")
        if last:
            print(f"  last good copy: {time.strftime('%Y-%m-%d %H:%M', time.localtime(float(last)))}")
        return 0
    if a.cmd == "now":
        st = run_backup(data_dir, dest)
        print(("Copied " + ", ".join(f["name"] for f in st["files"]) + f" to {dest}") if st["ok"] else f"Failed: {st['error']}")
        return 0 if st["ok"] else 1
    if server_running() and not a.force:
        print("Guardian is still running. Stop it first (schtasks /End /TN guardian-server, and end its python "
              "process), then run this again.", file=sys.stderr)
        return 3
    snap = resolve_snapshot(dest, a.name)
    done = restore(data_dir, snap)
    print(f"Restored {', '.join(done)} from {snap}. The replaced files were kept as *.pre-restore-*. Start Guardian again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
