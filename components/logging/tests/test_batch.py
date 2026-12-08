import sqlite3
from contextlib import closing
from queue import Full
from threading import Event, Thread

import pytest
from atlas_richie.logging import AccessLog, BufferedAuditSink, Operator, OperationLogger, SQLiteAuditSink


def event(title):
    return AccessLog(title, "2026-12-02T00:00:00+00:00", 1, Operator())


def titles(path):
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT title FROM atlas_access_log ORDER BY id")]


def test_rollback_preserves_batch_and_bounded_capacity_until_retry(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = SQLiteAuditSink(path)
    batch = BufferedAuditSink(store.write_batch, capacity=2, batch_size=2, flush_interval=None)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER reject_bad BEFORE INSERT ON atlas_access_log
                      WHEN NEW.title='bad' BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    batch(event("accepted"))
    batch(event("bad"))
    with pytest.raises(sqlite3.IntegrityError):
        batch.flush()
    assert not titles(path) and batch.pending == 2
    with pytest.raises(Full):
        batch(event("outside bound"))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER reject_bad")
    assert batch.flush() == 2 and titles(path) == ["accepted", "bad"]
    batch.close()


def test_uncertain_commit_replays_after_close_and_migrates_existing_table(tmp_path):
    path = tmp_path / "old.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE atlas_access_log (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, operate_time TEXT NOT NULL, elapsed_ms INTEGER NOT NULL,
                tenant_id INTEGER, operator_id TEXT, operator TEXT, method TEXT, url TEXT, status INTEGER, error_type TEXT
            )
        """)
        db.execute("INSERT INTO atlas_access_log(title, operate_time, elapsed_ms) VALUES ('legacy', 'before', 1)")
    storage = SQLiteAuditSink(path)
    attempts = []

    def uncertain(records):
        storage.write_batch(records)
        attempts.append([r.event_id for r in records])
        if len(attempts) == 1:
            raise OSError("commit result unavailable")

    buffer = BufferedAuditSink(uncertain, capacity=3, batch_size=2, flush_interval=None)
    audit = OperationLogger(buffer)

    @audit.trace("operation")
    def action():
        pass

    action()
    action()
    action()
    with pytest.raises(OSError):
        buffer.close()
    assert titles(path) == ["legacy", "operation", "operation"]
    assert buffer.pending == 3
    with pytest.raises(RuntimeError):
        buffer(event("too late"))
    buffer.close()
    buffer.close()
    assert attempts[0] == attempts[1]
    assert titles(path) == ["legacy", "operation", "operation", "operation"]


def test_periodic_flush_counts_inflight_records_and_drains_shutdown():
    started, unblock = Event(), Event()
    committed = []

    def writer(records):
        started.set()
        assert unblock.wait(3)
        committed.extend(row.title for row in records)

    with BufferedAuditSink(writer, capacity=2, batch_size=1, flush_interval=0.02) as sink:
        sink(event("1"))
        assert started.wait(2)
        sink(event("2"))
        with pytest.raises(Full):
            sink(event("3"))
        flush = Thread(target=sink.flush)
        flush.start()
        unblock.set()
        flush.join(2)
        assert not flush.is_alive()
    assert committed == ["1", "2"]
