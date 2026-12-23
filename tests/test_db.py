import sqlite3

import pytest

from protonback.db import AlreadyRunning, Database, RunLock, SyncState
from protonback.diff import FileStat


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "index.sqlite")


def test_upsert_and_entries(db):
    db.upsert_file("docs", "a.txt", FileStat(5, 100))
    db.upsert_file("docs", "a.txt", FileStat(7, 200))
    db.upsert_file("other", "b.txt", FileStat(1, 1))
    assert db.entries("docs") == {"a.txt": FileStat(7, 200)}


def test_remove_file(db):
    db.upsert_file("docs", "a.txt", FileStat(5, 100))
    db.remove_file("docs", "a.txt")
    assert db.entries("docs") == {}


def test_run_lifecycle(db):
    run_id = db.start_run("/tmp/log")
    db.finish_run(run_id, "ok", new=3, changed=1, message="")
    runs = db.last_runs()
    assert len(runs) == 1
    assert runs[0].status == "ok"
    assert runs[0].new_count == 3
    assert runs[0].finished_at is not None
    assert runs[0].log_path == "/tmp/log"


def test_last_runs_orders_newest_first(db):
    first = db.start_run("a")
    db.finish_run(first, "ok")
    second = db.start_run("b")
    db.finish_run(second, "failed")
    runs = db.last_runs()
    assert [r.log_path for r in runs] == ["b", "a"]


def test_run_lock_blocks_second_acquire(tmp_path):
    lock_path = tmp_path / "run.lock"
    with RunLock(lock_path):
        with pytest.raises(AlreadyRunning):
            with RunLock(lock_path):
                pass
    # nach Freigabe wieder möglich
    with RunLock(lock_path):
        pass


def test_abort_stale_runs_only_touches_running(tmp_path):
    db = Database(tmp_path / "index.sqlite")
    done, stale = db.start_run("a.log"), db.start_run("b.log")
    db.finish_run(done, "ok")
    assert db.abort_stale_runs() == 1
    assert {r.id: r.status for r in db.last_runs()} == {done: "ok", stale: "aborted"}


def test_sync_state_roundtrip(db):
    old, new = SyncState(1, 2, "a", "a"), SyncState(3, 4, "b", "rev:9")
    db.sync_put("p1", "x.txt", old)
    db.sync_put("p1", "x.txt", new)
    db.sync_put("p2", "x.txt", old)
    db.sync_put("p1", "weg.txt", old)
    db.sync_drop("p1", "weg.txt")
    assert db.sync_entries("p1") == {"x.txt": new}
    assert db.sync_entries("p2") == {"x.txt": old}


def test_sync_folders_roundtrip(db):
    for pair, folder in (("p1", "a"), ("p1", "a"), ("p1", "b"), ("p2", "c")):
        db.sync_put_folder(pair, folder)
    db.sync_drop_folder("p1", "b")
    assert (db.sync_folders("p1"), db.sync_folders("p2")) == ({"a"}, {"c"})


def test_abort_stale_runs_only_affects_its_mode(db):
    db.start_run("backup.log")
    db.start_run("sync.log", mode="sync")
    assert db.abort_stale_runs() == 1
    assert [(r.mode, r.status) for r in db.last_runs()] == [("sync", "running"), ("backup", "aborted")]
    assert [r.log_path for r in db.last_runs(mode="sync")] == ["sync.log"]


def test_old_database_gets_mode_column(tmp_path):
    path = tmp_path / "alt.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT,"
                " status TEXT NOT NULL, new_count INTEGER NOT NULL DEFAULT 0, changed_count INTEGER NOT NULL DEFAULT 0,"
                " deleted_count INTEGER NOT NULL DEFAULT 0, failed_count INTEGER NOT NULL DEFAULT 0,"
                " message TEXT NOT NULL DEFAULT '', log_path TEXT NOT NULL DEFAULT '')")
    con.execute("INSERT INTO runs (started_at, status) VALUES ('2026', 'ok')")
    con.commit()
    con.close()
    assert [(r.status, r.mode) for r in Database(path).last_runs()] == [("ok", "backup")]
