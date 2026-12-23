import os
from pathlib import Path

import pytest

from protonback import __main__ as cli
from protonback import config, runner
from protonback.config import Config, Source, SyncPair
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


@pytest.fixture
def pair(tmp_path, remote, notes):
    nas = tmp_path / "sync"
    nas.mkdir()
    (nas / "nas.txt").write_text("nas")
    remote.put("/my-files/S/cloud.txt", "cloud")
    config.save(Config(sync=[SyncPair("s", str(nas), "/my-files/S", require_mount=False)]))
    return nas


def sync_runs():
    return Database(config.state_dir() / "index.sqlite").last_runs(mode="sync")


def test_sync_command(pair, remote, notes):
    assert cli.main(["sync"]) == 0
    assert (pair / "cloud.txt").read_text() == "cloud"
    assert "/my-files/S/nas.txt" in remote.files
    run = sync_runs()[0]
    assert (run.status, run.new_count, run.changed_count, run.deleted_count) == ("ok", 1, 1, 0)
    assert "Sync beendet: ok" in Path(run.log_path).read_text()
    assert notes == []


def test_sync_dry_run_leaves_no_trace(pair, remote, capsys):
    assert cli.main(["sync", "--dry-run"]) == 0
    assert "hochladen: nas.txt" in capsys.readouterr().err
    assert not (pair / "cloud.txt").exists() and sync_runs() == []


def test_sync_force_overrides_brake(pair, remote, notes):
    for i in range(60):
        (pair / f"f{i}").write_text(str(i))
    assert cli.main(["sync"]) == 0
    for i in range(55):
        (pair / f"f{i}").unlink()
    assert cli.main(["sync"]) == 1
    assert "--force" in notes[0]
    assert cli.main(["sync", "--force"]) == 0
    assert sync_runs()[0].deleted_count == 55


def test_backup_and_sync_do_not_block_each_other(pair, capsys):
    with RunLock(config.state_dir() / "run.lock"):
        assert cli.main(["sync"]) == 0
    with RunLock(config.state_dir() / "sync.lock"):
        assert cli.main(["sync"]) == 1
    assert "bereits aktiv" in capsys.readouterr().err


def test_missing_sections_are_explained(source, pair, capsys):
    assert cli.main([]) == 1  # pair hat die Config ohne Quellen gespeichert
    assert "Keine Quellen" in capsys.readouterr().err
    config.save(Config(sources=[Source("docs", str(source), "docs", require_mount=False)]))
    assert cli.main(["sync"]) == 1
    assert "Keine Sync-Ordner" in capsys.readouterr().err


def test_sync_notifies_only_on_change(pair, remote, notes):
    cli.main(["sync"])
    remote.patch(logged_in=False)
    for _ in range(3):
        assert cli.main(["sync"]) == 1
    assert len(notes) == 1 and "Anmeldung" in notes[0]
    remote.patch(logged_in=True)
    for number in (1, 2):  # gleiche Meldung, aber jedes Mal ein neuer Konflikt
        (pair / "nas.txt").write_text(f"nas {number}")
        remote.put("/my-files/S/nas.txt", f"cloud {number}")
        assert cli.main(["sync"]) == 0
        assert len(notes) == 1 + number and "Konflikt" in notes[-1]


def test_old_logs_are_removed(source, tmp_path):
    logs = config.state_dir() / "logs"
    logs.mkdir(parents=True)
    old, other = logs / "sync-20250101-000000.log", logs / "eigenes.txt"
    for path in (old, other):
        path.write_text("x")
        os.utime(path, (0, 0))
    cli.main([])
    assert not old.exists() and other.exists()
    assert len(list(logs.glob("run-*.log"))) == 1


@pytest.fixture
def units(monkeypatch):
    seen = []
    monkeypatch.setattr(cli.scheduler, "install", lambda *args, **kw: seen.append(("install", *args, *kw.values())))
    monkeypatch.setattr(cli.scheduler, "remove", lambda unit: seen.append(("remove", unit)))
    monkeypatch.setattr(cli.scheduler, "next_run", lambda unit: "morgen")
    return seen


def test_timer_installs_only_backup(source, units, capsys):
    assert cli.main(["timer"]) == 0
    assert units == [("install", "protonback", "*-*-* 03:00:00", "backup", True), ("remove", "protonback-sync")]
    assert "morgen" in capsys.readouterr().out


def test_timer_installs_only_sync(pair, units):
    assert cli.main(["timer"]) == 0
    assert units == [("remove", "protonback"), ("install", "protonback-sync", "hourly", "sync", False)]


def test_timer_without_any_folder_is_explained(units, capsys):
    assert cli.main(["timer"]) == 1
    assert units == [] and "Nichts konfiguriert" in capsys.readouterr().err


def test_timer_explains_invalid_schedule(source, units, monkeypatch, capsys):
    def reject(unit, schedule, command, retry):
        raise ValueError(f"Ungültiger Zeitplan: {schedule}")

    monkeypatch.setattr(cli.scheduler, "install", reject)
    assert cli.main(["timer"]) == 1
    assert "Ungültiger Zeitplan" in capsys.readouterr().err
