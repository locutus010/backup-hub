import logging
import os
import shutil
from datetime import datetime

import pytest

from protonback import engine
from protonback.config import Config, Source
from protonback.db import Database
from protonback.engine import run_backup
from protonback.proton import ProtonClient, ProtonError

LOG = logging.getLogger("test")
NOW = datetime(2026, 12, 23, 3, 0, 0)
NAS = "/my-files/backup/nas/docs"
ARCHIV = "/my-files/backup/archive"


class Env:
    def __init__(self, tmp_path, remote):
        self.src = tmp_path / "quelle"
        (self.src / "sub").mkdir(parents=True)
        (self.src / "a.txt").write_text("hallo")
        (self.src / "sub" / "b.txt").write_text("welt")
        self.cfg = Config(sources=[Source("docs", str(self.src), "docs", require_mount=False)])
        self.db = Database(tmp_path / "index.sqlite")
        self.remote = remote

    def run(self, **kwargs):
        return run_backup(self.cfg, self.db, ProtonClient(), LOG, **({"now": NOW} | kwargs))

    def change(self, name, text):
        f = self.src / name
        f.write_text(text)
        os.utime(f, ns=(0, f.stat().st_mtime_ns + 10**10))


@pytest.fixture
def env(tmp_path, remote, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    return Env(tmp_path, remote)


def test_first_run_creates_folders_and_uploads(env):
    result = env.run()
    assert (result.status, result.new) == ("ok", 2)
    assert set(env.remote.files) == {f"{NAS}/a.txt", f"{NAS}/sub/b.txt"}
    assert set(env.db.entries(NAS)) == {"a.txt", "sub/b.txt"}


def test_second_run_does_nothing(env):
    env.run()
    result = env.run()
    assert (result.new, result.changed, result.deleted, result.failed) == (0, 0, 0, 0)


def test_new_cloud_path_gets_a_complete_backup(env):
    env.run()
    env.cfg.remote_root = "/my-files/neu"
    result = env.run()
    assert (result.new, result.deleted) == (2, 0)
    assert "/my-files/neu/docs/sub/b.txt" in env.remote.files
    assert f"{NAS}/sub/b.txt" in env.remote.files


def test_renamed_source_does_not_start_over(env):
    env.run()
    env.cfg.sources[0].name = "dokumente"
    assert env.run().new == 0


def test_changed_file_becomes_new_version_without_archive(env):
    env.run()
    env.change("a.txt", "neu")
    assert env.run().changed == 1
    assert env.remote.files[f"{NAS}/a.txt"] == ["hallo", "neu"]
    assert ARCHIV not in env.remote.folders


def test_deleted_file_moves_to_archive_with_all_versions(env):
    env.run()
    env.change("sub/b.txt", "neu")
    env.run()
    (env.src / "sub" / "b.txt").unlink()
    assert env.run().deleted == 1
    assert env.remote.files[f"{ARCHIV}/2026-12-23_03-00-00/docs/sub/b.txt"] == ["welt", "neu"]
    assert f"{NAS}/sub/b.txt" not in env.remote.files
    assert "sub/b.txt" not in env.db.entries(NAS)


def test_failed_archiving_keeps_file_and_index(env):
    env.run()
    (env.src / "a.txt").unlink()
    env.remote.patch(fail={"move": 99})
    result = env.run()
    assert (result.status, result.failed, result.deleted) == ("ok_with_errors", 1, 0)
    assert f"{NAS}/a.txt" in env.remote.files
    assert "a.txt" in env.db.entries(NAS)
    env.remote.patch(fail={})
    assert env.run().deleted == 1


def test_silently_failed_move_keeps_file_and_index(env):
    for _ in range(2):  # zweimal dasselbe Archiv: der Name ist beim zweiten Mal belegt
        (env.src / "a.txt").write_text("hallo")
        env.run()
        (env.src / "a.txt").unlink()
        result = env.run()
    assert (result.status, result.failed, result.deleted) == ("ok_with_errors", 1, 0)
    assert f"{NAS}/a.txt" in env.remote.files
    assert "a.txt" in env.db.entries(NAS)


def test_deleted_file_already_missing_in_cloud_is_deindexed(env):
    env.run()
    (env.src / "a.txt").unlink()
    env.remote.patch(files={f"{NAS}/sub/b.txt": ["welt"]})
    assert env.run().status == "ok"
    assert "a.txt" not in env.db.entries(NAS)


def test_missing_mount_aborts_before_any_change(env):
    env.cfg.sources[0].require_mount = True
    result = env.run()
    assert result.status == "failed" and "Mount fehlt" in result.message
    assert env.remote.files == {}


def test_empty_source_with_index_aborts(env):
    env.run()
    (env.src / "a.txt").unlink()
    (env.src / "sub" / "b.txt").unlink()
    result = env.run()
    assert result.status == "failed" and "leer" in result.message
    assert len(env.remote.files) == 2


def test_unreadable_folder_aborts(env):
    env.run()
    (env.src / "sub").chmod(0)
    try:
        result = env.run()
    finally:
        (env.src / "sub").chmod(0o755)
    assert result.status == "failed" and "nicht lesbar" in result.message
    assert len(env.remote.files) == 2


def test_mount_lost_during_scan_aborts(env, monkeypatch):
    env.run()
    answers = iter([None, "Mount fehlt: /x"])
    monkeypatch.setattr(engine, "_check_sources", lambda cfg: next(answers))
    monkeypatch.setattr(engine, "scan_source", lambda root: {"a.txt": env.db.entries(NAS)["a.txt"]})
    assert env.run().status == "failed"
    assert len(env.remote.files) == 2


def test_expired_session_and_network_error_abort(env, monkeypatch):
    env.remote.patch(logged_in=False)
    assert "Anmeldung" in env.run().message

    def offline(self):
        raise ProtonError("fetch failed")

    monkeypatch.setattr(ProtonClient, "check_session", offline)
    result = env.run()
    assert result.status == "failed" and "nicht erreichbar" in result.message


def test_upload_retries_then_reports_failure_and_catches_up(env):
    env.remote.patch(fail={"upload": 1})
    assert env.run().status == "ok"
    env.change("a.txt", "neu")
    env.remote.patch(fail={"upload": 99})
    assert (env.run().failed, env.remote.files[f"{NAS}/a.txt"]) == (1, ["hallo"])
    env.remote.patch(fail={})
    assert env.run().changed == 1


def test_network_loss_during_run_aborts_instead_of_trying_every_file(env, monkeypatch):
    sessions, uploads = iter([True]), []

    def check_session(self):
        if next(sessions, False):
            return True
        raise ProtonError("fetch failed")

    def upload(self, local, remote_dir):
        uploads.append(local.name)
        raise ProtonError("fetch failed")

    monkeypatch.setattr(ProtonClient, "check_session", check_session)
    monkeypatch.setattr(ProtonClient, "upload", upload)
    result = env.run()
    assert result.status == "failed" and "nicht erreichbar" in result.message
    assert uploads == ["a.txt"] * engine.RETRIES


def test_source_loss_during_run_aborts(env, monkeypatch):
    def upload(self, local, remote_dir):
        shutil.rmtree(env.src, ignore_errors=True)
        raise ProtonError("file not readable")

    monkeypatch.setattr(ProtonClient, "upload", upload)
    result = env.run()
    assert (result.status, result.failed) == ("failed", 1)
    assert "Quelle fehlt" in result.message


def test_unsupported_name_fails_without_retries(env, monkeypatch):
    (env.src / "{x,y}.txt").write_text("x")
    monkeypatch.setattr(engine.time, "sleep", lambda s: pytest.fail("unnötige Wiederholung"))
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 2, 1)


@pytest.fixture
def groups(env, monkeypatch):
    """Fünf Dateien in einem Ordner; sammelt, was je Gruppen-Aufruf hochgeladen wird."""
    shutil.rmtree(env.src / "sub")
    (env.src / "a.txt").unlink()
    for name in "abcde":
        (env.src / name).write_text(name * 10)
    seen, original = [], ProtonClient.upload_many

    def upload_many(self, paths, remote_dir):
        seen.append("".join(p.name for p in paths))
        return original(self, paths, remote_dir)

    monkeypatch.setattr(ProtonClient, "upload_many", upload_many)
    return seen


def test_files_of_one_folder_go_up_together(env, groups):
    assert env.run().new == 5
    assert groups == ["abcde"]
    assert set(env.db.entries(NAS)) == set("abcde")


def test_folders_are_never_mixed(env):
    (env.src / "sub" / "a.txt").write_text("gleicher Name, anderer Ordner")
    env.run()
    assert env.remote.files[f"{NAS}/a.txt"] == ["hallo"]
    assert env.remote.files[f"{NAS}/sub/a.txt"] == ["gleicher Name, anderer Ordner"]


def test_same_folder_in_two_sources_goes_to_both_targets(env):
    env.cfg.sources.append(Source("kopie", str(env.src), "kopie", require_mount=False))
    assert env.run().new == 4
    assert {f"{NAS}/a.txt", "/my-files/backup/nas/kopie/a.txt"} <= set(env.remote.files)
    assert len(env.remote.files) == 4


@pytest.mark.parametrize("limit, value, expected", [("BATCH_FILES", 2, ["ab", "cd", "e"]),
                                                    ("BATCH_BYTES", 25, ["ab", "cd", "e"]),
                                                    ("BATCH_BYTES", 5, ["a", "b", "c", "d", "e"])])
def test_group_limits(env, groups, monkeypatch, limit, value, expected):
    monkeypatch.setattr(engine, limit, value)
    assert env.run().new == 5
    assert groups == expected


def test_bad_file_does_not_spoil_its_group(env, groups):
    env.remote.patch(folders=["/my-files", "/my-files/backup", "/my-files/backup/nas", NAS, f"{NAS}/c"])
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 4, 1)
    assert set(env.db.entries(NAS)) == set("abde")
    assert groups[0] == "abcde" and set(groups[1:]) == {"c"}


def test_failed_group_falls_back_to_single_files(env, groups):
    env.remote.patch(fail={"upload": 1})
    assert (env.run().status, len(env.remote.files)) == ("ok", 5)
    assert groups == ["abcde", "a", "b", "c", "d", "e"]


def test_unsupported_name_stays_out_of_the_group(env, groups):
    (env.src / "{x,y}").write_text("x")
    result = env.run()
    assert (result.new, result.failed) == (5, 1)
    assert groups == ["abcde"]


def test_abort_keeps_finished_groups(env, groups, monkeypatch):
    monkeypatch.setattr(engine, "BATCH_FILES", 2)

    def stop(progress):
        if progress.done == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        env.run(on_progress=stop)
    assert set(env.db.entries(NAS)) == {"a", "b"}
    assert env.run().new == 3


def test_filename_that_is_not_utf8_fails_alone(env):
    with open(os.fsencode(env.src) + b"/gr\xfc\xdfe.txt", "w") as fh:
        fh.write("x")
    seen = []
    result = env.run(on_progress=seen.append)
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 2, 1)
    assert len(env.remote.files) == 2
    assert all(p.current.encode() is not None for p in seen)


@pytest.mark.parametrize("keep_days, survivors", [(90, ["2026-12-01_03-00-00", "notizen"]),
                                                  (0, ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "notizen"])])
def test_retention(env, keep_days, survivors):
    names = ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "notizen"]
    env.remote.patch(folders=["/my-files", "/my-files/backup", ARCHIV, *(f"{ARCHIV}/{n}" for n in names)])
    env.cfg.archive_keep_days = keep_days
    env.run()
    assert sorted(f.rsplit("/", 1)[1] for f in env.remote.folders if f.startswith(ARCHIV + "/")) == survivors


def test_progress_reports_start_and_end(env):
    seen = []
    env.run(on_progress=seen.append)
    assert (seen[0].total, seen[0].done, seen[-1].done) == (2, 0, 2)
