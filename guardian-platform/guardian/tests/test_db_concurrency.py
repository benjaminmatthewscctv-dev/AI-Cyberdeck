"""The shared sqlite connection must survive many request threads at once (the stress test found
'bad parameter or other API misuse' on the deck hub when add-ons used the raw connection from FastAPI's
thread pool). The add-ons now get db.conn_shared, a lock-serialized proxy."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

from guardian.db import DB, LockedConnection
from guardian.guardian_addons.tokens import TokenStore


def test_proxy_looks_like_a_cursor():
    db = DB(":memory:")
    c = db.conn_shared
    assert isinstance(c, LockedConnection) and c.row_factory is sqlite3.Row      # passthrough attribute
    c.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT)")
    ins = c.execute("INSERT INTO t(name) VALUES (?)", ("a",))
    assert ins.lastrowid == 1 and ins.rowcount == 1
    c.execute("INSERT INTO t(name) VALUES (?)", ("b",))
    cur = c.execute("SELECT id, name FROM t ORDER BY id")
    assert [d[0] for d in cur.description] == ["id", "name"]
    first = cur.fetchone()
    assert first["name"] == "a" and first[0] == 1                                # sqlite3.Row semantics kept
    assert [r["name"] for r in cur.fetchall()] == ["b"]
    assert cur.fetchone() is None
    assert [r["name"] for r in c.execute("SELECT name FROM t")] == ["a", "b"]    # iteration
    upd = c.execute("UPDATE t SET name='z'")
    assert upd.rowcount == 2
    c.commit()


def test_many_threads_share_one_connection_without_errors():
    db = DB(":memory:")
    tokens = TokenStore(db.conn_shared)                      # SELECT + UPDATE last_seen + commit on every lookup
    minted = [tokens.mint(f"phone {i}", "phone")[1] for i in range(8)]
    errors: list[BaseException] = []
    barrier = threading.Barrier(32)

    def worker(n: int):
        try:
            barrier.wait(timeout=10)
            for i in range(250):
                tok = minted[(n + i) % len(minted)]
                assert tokens.lookup(tok) is not None            # add-on path, raw-style conn use
                if i % 10 == 0:
                    db.rows("SELECT COUNT(*) AS n FROM api_devices")  # core path, interleaved
                    db.conn_shared.execute("SELECT id FROM api_devices WHERE id=?", (1,)).fetchall()
        except BaseException as exc:  # noqa: BLE001 - collect everything, including InterfaceError
            errors.append(exc)

    with ThreadPoolExecutor(32) as ex:
        list(ex.map(worker, range(32)))
    assert not errors, f"{len(errors)} errors, first: {errors[0]!r}"
    assert len(tokens.list()) == 8


def test_reentrant_lock_allows_nested_core_calls():
    db = DB(":memory:")
    with db.lock:                                            # an add-on holding the lock...
        assert db.row("SELECT 1 AS one")["one"] == 1         # ...may still call core DB methods
        assert db.conn_shared.execute("SELECT 2 AS two").fetchone()["two"] == 2   # ...and the proxy (no deadlock)
