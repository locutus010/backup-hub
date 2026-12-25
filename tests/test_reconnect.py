"""Ist die Cloud beim Start eines Laufs kurz nicht erreichbar, versucht er es erneut."""
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from backup_hub import config, engine
from backup_hub.cloud import CliMissing, CloudError
from backup_hub.config import Config, Source, SyncPair
from backup_hub.db import Database
from backup_hub.engine import run_backup
from backup_hub.filen import FilenClient
from backup_hub.proton import ProtonClient
from backup_hub.runner import execute_job
from backup_hub.syncer import run_sync

PAUSES = engine.RECONNECT  # vor den Tests gelesen, dort sind die Pausen 0
OFFLINE = CloudError("Filen lässt sich gerade nicht erreichen.")


@pytest.fixture(params=["backup", "sync"])
def env(request, tmp_path, filen_cloud, caplog):
    """Ein Job mit Filen, dessen Verbindungsprüfung der Reihe nach die Antworten aus `answers` gibt."""
    caplog.set_level(logging.INFO)
    nas = tmp_path / "nas"
    nas.mkdir()
    (nas / "a.txt").write_text("hallo")
    if request.param == "backup":
        cfg = Config(sources=[Source("docs", str(nas), "docs", require_mount=False, cloud="filen", id="j")])
    else:
        cfg = Config(sync=[SyncPair("docs", str(nas), "/S", require_mount=False, cloud="filen", id="j")])
    db, cancel = Database(tmp_path / "i.sqlite"), threading.Event()
    env = SimpleNamespace(answers=[], asked=0, cfg=cfg, db=db, cancel=cancel, cloud=filen_cloud, log=caplog, nas=nas)

    class Client(FilenClient):
        def check_session(self):
            env.asked += 1
            answer = env.answers.pop(0) if env.answers else True
            if isinstance(answer, Exception):
                raise answer
            return answer

    def run(**kwargs):
        work = run_backup if request.param == "backup" else run_sync
        with Client(cancel) as client:
            return work(cfg, db, client, logging.getLogger("test"), **kwargs)

    env.run = run
    return env


def test_short_outage_does_not_stop_the_run(env):
    env.answers = [OFFLINE, OFFLINE, OFFLINE]
    assert env.run().status == "ok"
    assert env.asked == 4
    assert [v[-1] for v in env.cloud.files.values()] == ["hallo"]


def test_each_failed_attempt_is_logged_with_its_reason(env):
    env.answers = [OFFLINE, CloudError("Status 503")]
    env.run()
    notes = [r.getMessage() for r in env.log.records if r.levelno == logging.WARNING]
    assert len(notes) == 2
    assert "Filen" in notes[0] and "lässt sich gerade nicht erreichen" in notes[0]
    assert "Status 503" in notes[1]


def test_long_outage_ends_the_run_without_touching_anything(env):
    env.answers = [OFFLINE] * 9
    result = env.run()
    assert (result.status, env.asked) == ("failed", 4)
    assert "Filen nicht erreichbar" in result.message
    assert env.cloud.files == {}


@pytest.mark.parametrize("answer, message", [(False, "abgelaufen"), (CliMissing("CLI fehlt"), "CLI fehlt")])
def test_waiting_does_not_help_here(env, answer, message):
    env.answers = [answer] * 9
    result = env.run()
    assert (result.status, env.asked) == ("failed", 1)
    assert message in result.message


def test_login_expired_during_the_outage_is_reported(env):
    env.answers = [OFFLINE, False]
    assert "abgelaufen" in env.run().message
    assert env.asked == 2


def test_mount_lost_during_the_outage_stops_the_run(env):
    def gone(progress):
        if progress.current:
            env.nas.rename(env.nas.with_name("weg"))

    env.answers = [OFFLINE]
    result = env.run(on_progress=gone)
    assert (result.status, env.asked) == ("failed", 1)
    assert "Quelle fehlt" in result.message


def test_run_can_be_cancelled_while_waiting(env, monkeypatch):
    monkeypatch.setattr(engine, "RECONNECT", (60.0,))
    env.answers = [OFFLINE]
    threading.Timer(0.1, env.cancel.set).start()
    begin = time.monotonic()
    result = env.run()
    assert (result.status, result.message) == ("stopped", "Angehalten.")
    assert time.monotonic() - begin < 10


def test_waiting_is_shown_and_cleared(env):
    seen = []
    env.answers = [OFFLINE]
    env.run(on_progress=seen.append)
    assert "Filen ist gerade nicht erreichbar" in seen[0].current and seen[0].total == 0
    assert seen[1].current == ""


def test_check_reports_failures_in_the_container_log(env, capsys, monkeypatch):
    """Ein Probelauf hat kein eigenes Log, seine Fehler stehen mit Uhrzeit und Job auf stderr."""
    monkeypatch.setattr(ProtonClient, "check_session", lambda self: pytest.fail("falscher Anbieter"))
    env.cloud.patch(offline=True)
    with FilenClient() as client:
        result = execute_job(env.cfg, env.cfg.jobs[0], env.db, client, dry_run=True)
    said = capsys.readouterr().err.splitlines()
    assert result.status == "failed"
    assert len(said) == 4 and all(line[:2] == "20" and "nicht erreichbar" in line for line in said)
    assert "docs" in said[-1]
    assert not (config.state_dir() / "logs").exists()


def test_successful_check_stays_silent(env, capsys):
    with FilenClient() as client:
        assert execute_job(env.cfg, env.cfg.jobs[0], env.db, client, dry_run=True).status == "ok"
    assert capsys.readouterr().err == ""


def test_waits_about_two_minutes_in_total():
    assert len(PAUSES) == 3 and sum(PAUSES) == 120
