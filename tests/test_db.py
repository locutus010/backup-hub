import sqlite3

import pytest

from protonback.db import AlreadyRunning, Database, PlanState, RunLock, SyncState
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
    db = Database(path)
    run = db.start_run("x.log", job="j1")
    db.finish_run(run, "failed", details='{"a": 1}')
    assert (db.run(run).job, db.run(run).details) == ("j1", '{"a": 1}')


def version(db, relpath, replaced_at, job="j", kind="changed", path=None):
    db.add_version(job, relpath, saved_at="2026-01-01", replaced_at=replaced_at, size=3, kind=kind,
                   archive_path=path or f"/arch/{replaced_at}/{relpath}")


def test_versions_newest_first_and_below_folder(db):
    version(db, "a%b/x", "2026-01-02")
    version(db, "a%b/x", "2026-01-03", kind="deleted")
    version(db, "a_b/x", "2026-01-02")
    version(db, "a%b/x", "2026-01-09", job="anderer")
    assert [(v.replaced_at, v.kind) for v in db.versions("j", "a%b/x")] == [("2026-01-03", "deleted"), ("2026-01-02", "changed")]
    assert {v.relpath for v in db.versions_below("j", "a%b")} == {"a%b/x"}
    assert len(db.versions_below("j", "")) == 3
    newest = db.versions("j", "a%b/x")[0]
    assert db.version(newest.id) == newest and db.version(999) is None


def test_drop_versions_below_archive_folder(db):
    version(db, "x", "1", path="/arch/1/x")
    version(db, "x", "10", path="/arch/10/x")
    db.drop_versions("j", "/arch/1")
    assert [v.archive_path for v in db.versions("j", "x")] == ["/arch/10/x"]


def test_uploaded_at(db):
    db.upsert_file("docs", "a", FileStat(1, 1))
    assert db.uploaded_at("docs", "a").startswith("20") and db.uploaded_at("docs", "b") is None


def test_runs_can_be_paged_per_job(db):
    ids = [db.start_run("l", job=job) for job in ("a", "b", "a", "a")]
    assert [r.id for r in db.runs(job="a", limit=2)] == [ids[3], ids[2]]
    assert [r.id for r in db.runs(job="a", before=ids[2])] == [ids[0]]
    assert len(db.runs()) == 4 and db.run(999) is None


def test_plan_state_roundtrip(db):
    assert db.plan_state("a") is None
    for state in (PlanState("hourly", "2026-01-01T10:00:00", 0), PlanState("manual", None, 2)):
        db.put_plan_state("a", state)
        assert db.plan_state("a") == state
    run = db.start_run("l", job="a")
    db.drop_job("a")
    assert db.plan_state("a") is None and db.run(run)


def test_reader_is_not_blocked_by_writer(tmp_path):
    writer, reader = Database(tmp_path / "x.sqlite"), Database(tmp_path / "x.sqlite")
    reader.conn.execute("PRAGMA busy_timeout = 0")
    writer.conn.execute("BEGIN IMMEDIATE")
    writer.conn.execute("INSERT INTO runs (started_at, status) VALUES ('x', 'ok')")
    assert reader.runs() == []
    writer.conn.commit()
    assert len(reader.runs()) == 1
