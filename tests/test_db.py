import pytest

from protonback.db import AlreadyRunning, Database, RunLock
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
