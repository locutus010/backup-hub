from pathlib import Path

import pytest

from protonback import __main__ as cli
from protonback import config, runner
from protonback.config import Config, Source
from protonback.db import Database, RunLock


@pytest.fixture
def notes(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "notify", seen.append)
    return seen


@pytest.fixture
def source(tmp_path, remote, notes):
    src = tmp_path / "quelle"
    src.mkdir()
    (src / "a.txt").write_text("hi")
    config.save(Config(sources=[Source("docs", str(src), "docs", require_mount=False)]))
    return src


def last_run():
    return Database(config.state_dir() / "index.sqlite").last_runs()[0]


def test_run_uploads_and_records(source, remote, notes):
    assert cli.main(["run"]) == 0
    assert "/my-files/backup/nas/docs/a.txt" in remote.files
    assert (last_run().status, last_run().new_count) == ("ok", 1)
    assert "Lauf beendet: ok" in Path(last_run().log_path).read_text()
    assert notes == []


def test_failed_run_returns_1_and_notifies(source, remote, notes):
    remote.patch(logged_in=False)
    assert cli.main(["run"]) == 1
    assert last_run().status == "failed"
    assert "Anmeldung" in notes[0]


def test_crash_is_recorded_as_failed(source, monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("bumm")

    monkeypatch.setattr(runner, "run_backup", crash)
    assert cli.main(["run"]) == 1
    assert (last_run().status, last_run().message) == ("failed", "Unerwarteter Fehler: bumm")


def test_parallel_run_is_rejected(source, capsys):
    with RunLock(config.state_dir() / "run.lock"):
        assert cli.main(["run"]) == 1
    assert "bereits aktiv" in capsys.readouterr().err


@pytest.mark.parametrize("text, message", [
    ("", "Keine Quellen"),
    ("kaputt = = 1", "Konfiguration ungültig"),
    ('[[sources]]\nname = "x"\n', "Konfiguration ungültig"),
])
def test_bad_config_is_explained(capsys, text, message):
    config.config_path().parent.mkdir(parents=True)
    config.config_path().write_text(text)
    assert cli.main(["run"]) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["backup"], ["run"]])
def test_backup_is_the_default(source, remote, argv):
    assert cli.main(argv) == 0
    assert "/my-files/backup/nas/docs/a.txt" in remote.files


def test_timer_installs_schedule_from_config(source, monkeypatch, capsys):
    installed = []
    monkeypatch.setattr(cli.scheduler, "install", installed.append)
    monkeypatch.setattr(cli.scheduler, "next_run", lambda: "morgen")
    assert cli.main(["timer"]) == 0
    assert installed == ["*-*-* 03:00:00"]
    assert "morgen" in capsys.readouterr().out


def test_timer_explains_invalid_schedule(source, monkeypatch, capsys):
    def reject(schedule):
        raise ValueError(f"Ungültiger Zeitplan: {schedule}")

    monkeypatch.setattr(cli.scheduler, "install", reject)
    assert cli.main(["timer"]) == 1
    assert "Ungültiger Zeitplan" in capsys.readouterr().err
