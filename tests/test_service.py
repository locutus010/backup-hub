import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from backup_hub import config, disks, service
from backup_hub.config import Config, PhotoJob, Source, SyncPair
from backup_hub.db import AlreadyRunning, Database
from backup_hub.engine import Progress, RunResult
from backup_hub.service import Busy, Service
from backup_hub.syncer import SyncResult


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 23, 10, 15)

    def __call__(self):
        return self.now


class Runner:
    """Ersetzt execute_job: schreibt mit, hält auf Wunsch mitten im Lauf an."""

    def __init__(self):
        self.calls, self.results, self.active, self.most = [], {}, 0, 0
        self.gates: dict[str, threading.Event] = {}
        self.lock = threading.Lock()

    def __call__(self, cfg, job, db, client, *, dry_run=False, approved=None, on_start=None, on_progress=None):
        with self.lock:
            self.calls.append((job.name, "check" if dry_run else "run"))
            self.active += 1
            self.most = max(self.most, self.active)
        self.seen = job, approved, client
        try:
            result = self.results.get(job.name) or RunResult()
            if isinstance(result, Exception):
                raise result
            run = None if dry_run else db.start_run("x.log", config.kind(job), job.id)
            if run:
                on_start(run)
            try:
                on_progress(Progress(2, 0, "a"))
                if job.name in self.gates:
                    self.gates[job.name].wait(5)
                on_progress(Progress(2, 1, "b"))
            except service.Cancelled:
                result = RunResult("stopped", "Angehalten.")
            if run:
                details = '{"deletions": [["auf dem NAS löschen", "x"]]}' if getattr(result, "blocked", False) else ""
                db.finish_run(run, result.status, message=result.message, details=details)
            return result
        finally:
            with self.lock:
                self.active -= 1


def wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "Zeit abgelaufen"
        time.sleep(0.005)


class Env:
    def __init__(self, runner):
        self.clock, self.runner = Clock(), runner
        self.save(sources=[Source("a", "/x", "a", schedule="daily 03:00", id="a"), Source("b", "/y", "b", id="b")],
                  sync=[SyncPair("s", "/s", "/my-files/S", schedule="hourly", id="s")])
        self.service = Service(clock=self.clock, tick_seconds=3600)

    def save(self, **jobs):
        config.save(Config(**jobs))

    def tick(self, **delta):
        self.clock.now += timedelta(**delta)
        self.service.tick()
        self.idle()

    def idle(self):
        wait(lambda: all(j["state"] == "idle" for j in self.service.status()["jobs"]))

    def job(self, job_id):
        return next(j for j in self.service.status()["jobs"] if j["id"] == job_id)

    def names(self):
        return [name for name, _ in self.runner.calls]


@pytest.fixture
def env(monkeypatch):
    runner = Runner()
    monkeypatch.setattr(service, "execute_job", runner)
    env = Env(runner)
    env.service.start()
    env.idle()
    yield env
    for gate in runner.gates.values():
        gate.set()
    env.service.stop(5)


def test_new_schedule_does_not_run_immediately(env):
    env.tick()
    assert env.names() == []
    assert env.job("a")["next_at"] == "2026-12-24T03:00:00"
    env.service.update_job(Source("a", "/x", "a", schedule="daily 10:00", id="a"))
    env.tick(minutes=1)
    assert env.names() == [] and env.job("a")["next_at"] == "2026-12-24T10:00:00"


def test_due_job_runs_once_after_long_downtime(env):
    env.tick()
    env.tick(days=9)
    assert sorted(env.names()) == ["a", "s"]
    env.tick(minutes=1)
    assert len(env.names()) == 2


def test_missed_run_is_caught_up_after_restart(env):
    env.service.stop(5)
    env.clock.now += timedelta(days=1)
    env.service = Service(clock=env.clock, tick_seconds=3600)
    env.service.start()
    wait(lambda: sorted(env.names()) == ["a", "s"])


def test_paused_job_is_skipped(env):
    env.service.update_job(Source("a", "/x", "a", schedule="daily 03:00", id="a", paused=True))
    env.tick(days=1)
    assert env.names() == ["s"] and env.job("a")["next_at"] is None
    env.service.update_job(Source("a", "/x", "a", schedule="daily 03:00", id="a"))
    env.tick()
    assert env.names() == ["s"] and env.job("a")["next_at"] == "2026-12-25T03:00:00"


def test_failed_backup_retries_three_times(env):
    env.runner.results = {"a": RunResult("failed", "Netz weg"), "s": SyncResult("failed", "Netz weg")}
    env.tick(days=1)
    for _ in range(6):
        env.tick(minutes=10, seconds=1)
    assert env.names().count("a") == 4
    assert env.names().count("s") == 2  # nur zu seinen Terminen
    assert env.job("a")["next_at"] == "2026-12-25T03:00:00"
    assert env.job("a")["problem"] == "Netz weg"


def test_success_ends_retries(env):
    env.runner.results = {"a": RunResult("failed", "Netz weg")}
    env.tick(days=1)
    env.runner.results = {}
    for _ in range(3):
        env.tick(minutes=11)
    assert env.names().count("a") == 2 and env.job("a")["problem"] is None


def test_manual_failure_is_not_retried(env):
    env.runner.results = {"b": RunResult("failed", "Netz weg")}
    env.service.run_job("b")
    env.idle()
    env.tick(minutes=11)
    assert env.names() == ["b"]


def test_backup_and_sync_run_side_by_side(env):
    env.runner.gates = {"a": threading.Event(), "s": threading.Event()}
    env.service.run_job("a")
    env.service.run_job("s")
    wait(lambda: env.runner.active == 2)


def test_two_backups_run_one_after_another(env):
    env.runner.gates = {"a": threading.Event()}
    env.service.run_job("a")
    wait(lambda: env.job("a")["state"] == "running")
    env.service.run_job("b")
    assert env.job("b")["state"] == "queued"
    env.runner.gates["a"].set()
    env.idle()
    assert env.names() == ["a", "b"] and env.runner.most == 1


def test_own_order_holds_for_display_and_for_jobs_due_together(env):
    env.save(sources=[Source(n, f"/{n}", n, schedule="daily 03:00", id=n) for n in "abc"])
    env.tick()
    env.service.sort_jobs(["c", "a", "b"])
    assert [j["id"] for j in env.service.status()["jobs"]] == ["c", "a", "b"]
    env.tick(days=1)
    assert env.names() == ["c", "a", "b"]


def test_order_survives_adding_changing_and_deleting(env):
    ids = lambda: [j["id"] for j in env.service.status()["jobs"]]
    env.service.sort_jobs(["s", "b", "a"])
    new = env.service.add_job(Source("neu", "/n", "neu"))
    late = env.service.add_job(SyncPair("spät", "/t", "/my-files/T"))
    last = env.service.add_job(Source("noch einer", "/o", "o"))
    assert ids() == ["s", "b", "a", new.id, late.id, last.id]  # neue kommen ans Ende, gleich welcher Art
    env.service.update_job(Source("b anders", "/y", "b", id="b"))
    env.service.delete_job("a")
    assert ids() == ["s", "b", new.id, late.id, last.id]


def test_jobs_can_be_sorted_while_one_is_running(env):
    env.runner.gates["b"] = threading.Event()
    env.service.run_job("b")
    wait(lambda: env.job("b")["state"] == "running")
    env.service.sort_jobs(["b", "s", "a"])
    assert env.job("b")["state"] == "running"
    env.runner.gates["b"].set()
    env.idle()
    assert [j["id"] for j in env.service.status()["jobs"]] == ["b", "s", "a"]


def test_job_cannot_be_queued_twice(env):
    env.runner.gates = {"a": threading.Event()}
    env.service.run_job("a")
    for call in (env.service.run_job, env.service.check_job):
        with pytest.raises(Busy):
            call("a")
    with pytest.raises(KeyError):
        env.service.run_job("fehlt")


def test_running_job_cannot_be_deleted(env):
    env.runner.gates = {"a": threading.Event()}
    env.service.run_job("a")
    wait(lambda: env.job("a")["state"] == "running")
    with pytest.raises(Busy):
        env.service.delete_job("a")
    env.runner.gates["a"].set()
    env.idle()
    env.service.delete_job("a")
    assert [j.id for j in config.load().jobs] == ["b", "s"]


def test_edit_during_run_applies_next_time(env):
    env.runner.gates = {"b": threading.Event()}
    env.service.run_job("b")
    wait(lambda: env.job("b")["state"] == "running")
    env.service.update_job(Source("b", "/neu", "b", id="b"))
    env.runner.gates["b"].set()
    env.idle()
    assert env.runner.seen[0].local_path == "/y"
    env.service.run_job("b")
    env.idle()
    assert env.runner.seen[0].local_path == "/neu"


def test_check_result_is_kept_until_next_run(env):
    env.runner.results = {"b": RunResult(message="Probelauf", planned=[("hochladen", str(i)) for i in range(600)])}
    env.service.check_job("b")
    env.idle()
    check = env.job("b")["check"]
    assert (check["total"], len(check["planned"]), check["status"]) == (600, 500, "ok")
    assert env.job("b")["last_run"] is None
    env.service.run_job("b")
    env.idle()
    assert env.job("b")["check"] is None and env.job("b")["last_run"]["status"] == "ok"


def test_progress_and_cancel(env):
    env.runner.gates = {"a": threading.Event()}
    env.service.run_job("a")
    wait(lambda: env.job("a")["progress"])
    assert env.job("a")["progress"] == {"total": 2, "done": 0, "current": "a"}
    env.service.run_job("b")
    env.service.cancel("b")
    env.service.cancel("a")
    assert (env.job("a")["state"], env.job("b")["state"]) == ("stopping", "idle")
    env.runner.gates["a"].set()
    env.idle()
    assert env.names() == ["a"] and env.job("a")["last_run"]["status"] == "stopped"
    assert env.job("a")["problem"] is None


def test_cancel_also_ends_long_listings(env):
    env.runner.gates = {"s": threading.Event()}
    env.service.run_job("s")
    wait(lambda: env.job("s")["progress"])
    env.service.cancel("s")
    with pytest.raises(service.Cancelled):
        env.runner.seen[2].nodes("/my-files")


def test_stop_waits_for_current_group(env):
    env.runner.gates = {"a": threading.Event()}
    env.service.run_job("a")
    wait(lambda: env.job("a")["state"] == "running")
    threading.Timer(0.1, env.runner.gates["a"].set).start()
    env.service.stop(5)
    assert env.job("a")["last_run"]["status"] == "stopped"


def restart(env):
    env.service = Service(clock=env.clock, tick_seconds=3600)
    env.runner.gates, env.runner.calls = {}, []
    env.service.start()
    env.idle()


def test_shutdown_resumes_running_and_waiting_jobs(env):
    env.runner.gates = {"b": threading.Event()}
    env.service.run_job("b")  # Zeitplan "nur von Hand"
    wait(lambda: env.job("b")["progress"])
    env.service.run_job("a")
    threading.Timer(0.1, env.runner.gates["b"].set).start()
    env.service.stop(5)
    restart(env)
    assert sorted(env.names()) == ["a", "b"]
    restart(env)
    assert env.names() == []


def test_stopped_by_hand_does_not_resume(env):
    env.runner.gates = {"b": threading.Event()}
    env.service.run_job("b")
    wait(lambda: env.job("b")["progress"])
    env.service.cancel("b")
    env.runner.gates["b"].set()
    env.service.stop(5)
    restart(env)
    assert env.names() == []


def test_blocked_job_reports_and_approval_runs(env):
    env.runner.results = {"s": SyncResult("failed", "Notbremse", blocked=True)}
    env.service.run_job("s")
    env.idle()
    run = env.job("s")["blocked_run"]
    assert run and env.job("s")["problem"] == "Notbremse"
    with pytest.raises(ValueError):
        env.service.run_job("s", approved_run=run + 1)
    with pytest.raises(ValueError):
        env.service.run_job("b", approved_run=run)
    env.runner.results = {}
    env.service.run_job("s", approved_run=run)
    env.idle()
    assert env.runner.seen[1] == {("auf dem NAS löschen", "x")}
    assert env.job("s")["blocked_run"] is None
    with pytest.raises(ValueError):
        env.service.run_job("s", approved_run=run)


def test_locked_by_command_line_waits_and_tries_again(env):
    env.runner.results = {"b": AlreadyRunning("belegt")}
    env.service.run_job("b")
    wait(lambda: len(env.runner.calls) == 1 and env.job("b")["state"] == "queued")
    env.service.tick()
    env.runner.results = {}
    env.clock.now += timedelta(seconds=30)
    env.service.tick()
    time.sleep(0.05)
    assert len(env.runner.calls) == 1
    env.tick(seconds=31)
    assert len(env.runner.calls) == 2


def test_worker_survives_exception(env):
    env.runner.results = {"b": RuntimeError("bumm")}
    env.service.run_job("b")
    env.idle()
    assert "bumm" in env.job("b")["problem"]
    env.runner.results = {}
    env.service.run_job("b")
    env.idle()
    assert env.job("b")["problem"] is None


def test_broken_config_stops_jobs_but_not_service(env):
    good = config.config_path().read_text()
    config.config_path().write_text("kaputt = = 1")
    env.clock.now += timedelta(days=1)
    env.service.tick()
    status = env.service.status()
    assert status["jobs"] == [] and "Konfiguration ungültig" in status["config_error"]
    with pytest.raises(ValueError):
        env.service.add_job(Source("neu", "/n", "n"))
    assert config.config_path().read_text() == "kaputt = = 1"
    config.config_path().write_text(good)
    env.tick()
    assert sorted(env.names()) == ["a", "s"]


def test_add_and_change_jobs(env, monkeypatch):
    job = env.service.add_job(Source("neu", "/n", "neu", id="egal"))
    assert job.id != "egal" and config.load().job(job.id) == job
    with pytest.raises(ValueError, match="überschneiden"):
        env.service.add_job(Source("doppelt", "/n", "neu"))
    with pytest.raises(ValueError, match="Art"):
        env.service.update_job(SyncPair("a", "/x", "/my-files/A", id="a"))
    with pytest.raises(ValueError, match="Cloud eines Jobs"):
        env.service.update_job(Source("a", "/x", "a", id="a", cloud="filen"))
    with pytest.raises(KeyError):
        env.service.update_job(Source("x", "/x", "x", id="fehlt"))
    monkeypatch.setenv("BACKUP_HUB_NAS_ROOT", "/nas")
    with pytest.raises(ValueError, match="/nas"):
        env.service.add_job(Source("aussen", "/etc", "aussen"))


def test_interrupted_run_is_closed_on_start(env):
    env.service.stop(5)
    db = Database(config.state_dir() / "index.sqlite")
    run = db.start_run("x", "backup", "a")
    restart(env)
    assert db.run(run).status == "aborted"
    assert env.names() == ["a"]  # hart beendet: gleich weitermachen


def test_schedule_words(env):
    assert (env.job("a")["schedule_text"], env.job("a")["kind"]) == ("Täglich um 03:00", "backup")


def test_check_stopped_by_the_user_is_no_error(env):
    env.runner.gates["a"] = threading.Event()
    env.service.check_job("a")
    wait(lambda: env.job("a")["progress"])
    env.service.cancel("a")
    env.runner.gates["a"].set()
    env.idle()
    assert env.job("a")["check"] is None


def past(env, job, day, status="ok", hour=3, details="", **counts):
    """Ein beendeter Lauf an einem Tag im Dezember."""
    with closing(Database(config.state_dir() / "index.sqlite")) as db:
        run = db.start_run("x.log", "backup", job)
        db.finish_run(run, status, details=details, **counts)
        at = datetime(2026, 12, day, hour).astimezone(timezone.utc).isoformat()  # wie im Betrieb: Weltzeit
        db.conn.execute("UPDATE runs SET started_at = ?, finished_at = ? WHERE id = ?", (at, at, run))
        db.conn.commit()
    return run


def day(env, number, job="b"):
    return next(d for d in env.job(job)["days"] if d["day"] == f"2026-12-{number:02}")


def test_days_cover_two_weeks_up_to_today(env):
    past(env, "b", 9), past(env, "b", 10), past(env, "a", 12)
    days = env.job("b")["days"]
    assert [d["day"] for d in days] == [f"2026-12-{n:02}" for n in range(10, 24)]
    assert [d["state"] for d in days] == ["ok"] + ["none"] * 13


@pytest.mark.parametrize("status, details, state", [
    ("ok", "", "ok"), ("ok", '{"conflicts": 1}', "warn"), ("ok_with_errors", "", "warn"), ("stopped", "", "warn"),
    ("aborted", "", "warn"), ("failed", "", "failed"), ("failed", '{"deletions": [["auf dem NAS löschen", "x"]]}', "warn")])
def test_day_shows_how_its_run_ended(env, status, details, state):
    past(env, "b", 20, status, details=details)
    assert day(env, 20)["state"] == state


def test_day_counts_as_its_last_run_but_keeps_a_hint(env):
    past(env, "b", 19, "failed", hour=3), past(env, "b", 19, "ok", hour=4)
    past(env, "b", 20, "ok", hour=3), past(env, "b", 20, "failed", hour=4)
    assert (day(env, 19)["state"], day(env, 20)["state"]) == ("warn", "failed")


def test_run_after_midnight_counts_for_the_local_day(env, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        past(env, "b", 10, hour=0), past(env, "b", 20, hour=0)
        assert [d["day"] for d in env.job("b")["days"] if d["state"] == "ok"] == ["2026-12-10", "2026-12-20"]
    finally:
        monkeypatch.undo()
        time.tzset()


def test_day_sums_runs_and_files(env):
    past(env, "b", 20, new=2, changed=3), past(env, "b", 20, hour=5, deleted=1)
    assert (day(env, 20)["runs"], day(env, 20)["files"]) == (2, 6)


def test_running_job_is_not_counted_yet(env):
    with closing(Database(config.state_dir() / "index.sqlite")) as db:
        run = db.start_run("x.log", "backup", "b")
        db.conn.execute("UPDATE runs SET started_at = '2026-12-23T03:00:00' WHERE id = ?", (run,))
        db.conn.commit()
    assert day(env, 23)["state"] == "none"


# --- Platten

def all_runs():
    with closing(Database(config.state_dir() / "index.sqlite")) as db:
        return db.last_runs()


@pytest.fixture
def disk_env(env, slot):
    """Ein Job auf eine Platte, die gerade angeschlossen ist."""
    slot("usb")
    disk = disks.set_up("usb")
    env.slot = slot

    def job(schedule, **values):
        env.save(sources=[Source("p", "/x", "p", schedule=schedule, id="p", cloud="disk", disk=disk.id, disk_name="usb", **values)])
        env.tick()

    env.disk_job = job
    return env


def test_missing_disk_keeps_the_job_waiting(disk_env):
    env = disk_env
    env.disk_job("daily 03:00")
    env.slot.unplug("usb")
    env.tick(days=1), env.tick(days=3)
    assert env.names() == [] and all_runs() == []  # kein Fehlschlag im Verlauf
    shown = env.job("p")
    assert (shown["present"], shown["waiting"], shown["problem"]) == (False, True, None)
    env.slot("usb")
    env.tick(minutes=1)
    assert env.names() == ["p"]  # einmal, nicht viermal
    env.tick(minutes=1)
    assert env.names() == ["p"] and env.job("p")["next_at"] == "2026-12-28T03:00:00"
    assert (env.job("p")["present"], env.job("p")["waiting"]) == (True, False)


def test_job_starts_whenever_the_disk_is_plugged_in(disk_env):
    env = disk_env
    env.disk_job("connect")
    env.tick(days=1)
    assert env.names() == []  # sie war beim Einrichten schon da
    for times in (1, 2):
        env.slot.unplug("usb")
        env.tick(minutes=1)
        assert env.job("p")["waiting"]
        env.slot("usb")
        env.tick(minutes=1), env.tick(days=1)
        assert env.names() == ["p"] * times


def test_quick_replugging_between_two_looks_of_the_planner_counts(disk_env):
    """Die Oberfläche hat gesehen, dass die Platte weg war, der Planer nicht."""
    env = disk_env
    env.disk_job("connect")
    env.slot.unplug("usb")
    assert not env.job("p")["present"]
    env.slot("usb")
    env.tick(seconds=1)
    assert env.names() == ["p"]
    env.tick(minutes=1), env.tick(minutes=1)
    assert env.names() == ["p"]


def test_planner_looks_more_often_when_a_job_uses_a_disk(disk_env):
    env = disk_env
    env.service.tick()
    assert env.service.pause() == env.service.tick_seconds
    env.disk_job("connect")
    assert env.service.pause() == env.service.tick_seconds / 6


def test_restart_with_plugged_disk_starts_nothing(disk_env):
    env = disk_env
    env.disk_job("connect")
    env.service.stop(5)
    env.service = Service(clock=env.clock, tick_seconds=3600)
    env.service.start()
    env.tick(minutes=5)
    assert env.names() == []


def test_disk_that_wakes_up_slowly_was_not_unplugged(disk_env, monkeypatch):
    """Nach einem Neustart braucht eine schlafende Platte Sekunden bis zur ersten Antwort."""
    env = disk_env
    env.disk_job("connect")
    env.service.stop(5)
    gate, found = threading.Event(), disks.found
    monkeypatch.setattr(disks, "found", lambda: (gate.wait(5), found())[1])
    env.service = Service(clock=env.clock, tick_seconds=3600)
    env.service._disks = disks.Watch(patience=0.01)
    env.service.start()
    assert not env.job("p")["present"]
    gate.set()
    wait(lambda: env.job("p")["present"])
    env.tick(minutes=1)
    assert env.names() == []


def test_paused_disk_job_does_not_start(disk_env):
    env = disk_env
    env.disk_job("connect", paused=True)
    env.slot.unplug("usb")
    env.tick(minutes=1)
    env.slot("usb")
    env.tick(minutes=1)
    assert env.names() == [] and not env.job("p")["waiting"]


def test_pulled_disk_is_retried_after_reconnecting(disk_env):
    env = disk_env
    env.disk_job("connect")
    env.runner.results["p"] = RunResult("failed", "getrennt")
    env.slot.unplug("usb")
    env.tick(minutes=1)
    env.slot("usb")
    env.tick(minutes=1)
    env.slot.unplug("usb")
    env.tick(hours=1), env.tick(hours=1)
    assert env.names() == ["p"]
    env.runner.results["p"] = RunResult()
    env.slot("usb")
    env.tick(minutes=1), env.tick(hours=5)
    assert env.names() == ["p", "p"]


def test_by_hand_without_disk_is_refused(disk_env):
    env = disk_env
    env.disk_job("manual")
    env.slot.unplug("usb")
    for call in (env.service.run_job, env.service.check_job):
        with pytest.raises(Busy, match="„usb“ ist nicht angeschlossen"):
            call("p")
    env.slot("usb")
    env.service.run_job("p")
    env.idle()
    assert env.names() == ["p"]


def test_disk_of_a_job_is_fixed(disk_env):
    env = disk_env
    env.disk_job("manual")
    with pytest.raises(ValueError, match="Platte"):
        env.service.update_job(Source("p", "/x", "p", id="p", cloud="disk", disk="f" * 16, disk_name="andere"))


def test_status_lists_disks(disk_env):
    env = disk_env
    env.slot("neu")
    shown = env.service.status()["disks"]
    assert shown["mapped"] is True
    assert [(d["name"], bool(d["id"]), d["free"] > 0) for d in shown["found"]] == [("neu", False, True), ("usb", True, True)]


def test_photos_run_beside_backup_and_sync(env):
    photos = env.service.add_job(PhotoJob("f", "/f"))
    env.runner.gates |= {name: threading.Event() for name in "afs"}
    for job_id in ("a", "s", photos.id):
        env.service.run_job(job_id)
    wait(lambda: env.runner.active == 3)
    assert env.job(photos.id)["kind"] == "photos" and env.service.uses("proton")
    with pytest.raises(Busy):
        env.service.delete_job(photos.id)
    for gate in env.runner.gates.values():
        gate.set()
    env.idle()
    env.service.update_job(PhotoJob("neu", "/f", id=photos.id))
    assert env.job(photos.id)["name"] == "neu"
    env.service.delete_job(photos.id)
    assert config.load().photos == []


def test_failed_photos_are_retried(env):
    photos = env.service.add_job(PhotoJob("f", "/f", schedule="daily 10:20"))
    env.runner.results["f"] = RunResult("failed", "weg")
    env.tick(minutes=5)
    assert env.names() == ["f"] and env.job(photos.id)["next_at"] == "2026-12-23T10:30:00"


def test_stale_photo_run_is_closed_on_start(env):
    env.service.stop(5)
    with closing(service.open_db()) as db:
        run = db.start_run("x.log", "photos", "f")
        Service(clock=env.clock).close_stale_runs()
        assert db.run(run).status == "aborted"
