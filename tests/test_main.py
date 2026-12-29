import json
import os
from pathlib import Path

import pytest

from backup_hub import __main__ as cli
from backup_hub import config, runner
from backup_hub.config import Config, PhotoJob, Source, SyncPair
from backup_hub.db import Database, RunLock
from tests.conftest import FILEN_ACCOUNT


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


def test_command_line_is_used(source, remote, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["backup_hub", "sync"])
    assert cli.main() == 1
    assert "Keine Sync-Ordner" in capsys.readouterr().err


def test_backup_dry_run_leaves_no_trace(source, remote, capsys):
    assert cli.main(["backup", "--dry-run"]) == 0
    assert "hochladen: a.txt" in capsys.readouterr().err
    assert remote.files == {} and Database(config.state_dir() / "index.sqlite").runs() == []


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
def two(tmp_path, remote, notes):
    """Zwei Backups, von denen das erste scheitert, und ein Sync."""
    for name in ("eins", "zwei", "sync"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.txt").write_text(name)
    config.save(Config(sources=[Source("eins", str(tmp_path / "eins"), "eins"),
                                Source("zwei", str(tmp_path / "zwei"), "zwei", require_mount=False)],
                       sync=[SyncPair("s", str(tmp_path / "sync"), "/my-files/S", require_mount=False)]))


def all_runs():
    return Database(config.state_dir() / "index.sqlite").runs()


def test_all_jobs_of_a_kind_run_even_if_one_fails(two, remote, notes):
    assert cli.main([]) == 1
    assert {(r.job, r.status) for r in all_runs()} == {(config.load().sources[0].id, "failed"),
                                                      (config.load().sources[1].id, "ok")}
    assert "/my-files/backup/nas/zwei/x.txt" in remote.files and "/my-files/S/x.txt" not in remote.files
    assert len(notes) == 1 and "eins" in notes[0]
    assert len({r.log_path for r in all_runs()}) == 2


def test_job_option_runs_only_that_job(two, remote):
    assert cli.main(["backup", "--job", "zwei"]) == 0
    assert [r.job for r in all_runs()] == [config.load().sources[1].id]


@pytest.mark.parametrize("argv", [["backup", "--job", "s"], ["sync", "--job", "eins"]])
def test_unknown_job_is_explained(two, capsys, argv):
    assert cli.main(argv) == 1
    assert argv[2] in capsys.readouterr().err and all_runs() == []


def test_blocked_run_stores_deletions_as_details(pair, remote):
    for i in range(12):
        (pair / f"f{i}").write_text(str(i))
    cli.main(["sync"])
    for i in range(12):
        (pair / f"f{i}").unlink()
    cli.main(["sync"])
    [run] = all_runs()[:1]
    deletions = json.loads(run.details)["deletions"]
    assert run.status == "failed" and len(deletions) == 12
    assert ["in der Cloud löschen", "f0"] in deletions


@pytest.mark.parametrize("password, expected", [(FILEN_ACCOUNT["password"], 0), ("falsch", 1)])
def test_login_command_asks_and_saves(filen_cloud, tmp_path, monkeypatch, capsys, password, expected):
    saved = tmp_path / "filen" / ".filen-cli-auth-config"
    saved.unlink()
    answers = iter([password, ""])
    monkeypatch.setattr("builtins.input", lambda prompt: FILEN_ACCOUNT["email"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    assert cli.main(["login", "filen"]) == expected
    assert saved.exists() is (expected == 0)
    said = capsys.readouterr()
    assert ("verbunden" in said.out) if expected == 0 else ("Passwort stimmt nicht" in said.err)
    assert password not in said.out + said.err


def test_backup_to_a_disk(source, slot, capsys):
    from backup_hub import disks
    slot("usb")
    disk = disks.set_up("usb")
    config.save(Config(sources=[Source("docs", str(source), "docs", require_mount=False, cloud="disk", disk=disk.id, disk_name="usb")]))
    assert cli.main(["run"]) == 0
    assert (slot.root / "usb/backup-hub/aktuell/docs/a.txt").read_text() == "hi"
    slot.unplug("usb")
    assert cli.main(["run"]) == 1
    assert "nicht angeschlossen" in capsys.readouterr().err


def test_photos_command(tmp_path, remote, notes, capsys):
    nas = tmp_path / "fotos"
    nas.mkdir()
    remote.photo("u1", "a.jpg", "bild")
    config.save(Config(photos=[PhotoJob("Handy", str(nas), require_mount=False)]))
    assert cli.main(["photos", "--dry-run"]) == 0
    assert "laden: 2026/2026-12/a.jpg" in capsys.readouterr().err and [*nas.iterdir()] == []
    assert cli.main(["photos", "--job", "Handy"]) == 0
    assert (nas / "2026" / "2026-12" / "a.jpg").read_text() == "bild"
    run = last_run()
    assert (run.mode, run.status, run.new_count) == ("photos", "ok", 1)
    assert Path(run.log_path).name.startswith("photos-") and notes == []
