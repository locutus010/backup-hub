import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backup_hub import engine
from backup_hub.browse import history
from backup_hub.config import Config, Source
from backup_hub.db import Database
from backup_hub.engine import Cancelled, run_backup
from backup_hub.filen import FilenClient
from backup_hub.cloud import CloudError
from backup_hub.proton import ProtonClient

LOG = logging.getLogger("test")
NOW = datetime(2026, 12, 23, 3, 0, 0)
NAS = "/my-files/backup/nas/docs"
ARCHIV, WEG = "/my-files/backup/alte-versionen", "/my-files/backup/geloeschte-versionen"
FORMER = "/my-files/backup/archive"  # bis 0.9.1 für beides
OLD, GONE = f"{ARCHIV}/docs/2026-12-23_03-00-00", f"{WEG}/docs/2026-12-23_03-00-00"


class Env:
    def __init__(self, tmp_path, remote):
        self.src = tmp_path / "quelle"
        (self.src / "sub").mkdir(parents=True)
        (self.src / "a.txt").write_text("hallo")
        (self.src / "sub" / "b.txt").write_text("welt")
        self.cfg = Config(sources=[Source("docs", str(self.src), "docs", require_mount=False)])
        self.db = Database(tmp_path / "index.sqlite")
        self.remote = remote
        self.job = self.cfg.sources[0].id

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


def test_changed_file_keeps_old_version_in_archive(env):
    env.run()
    saved_at = env.db.uploaded_at(NAS, "a.txt")
    env.change("a.txt", "neuer")
    assert env.run().changed == 1
    assert env.remote.files[f"{NAS}/a.txt"] == ["hallo", "neuer"]
    assert env.remote.files[f"{OLD}/a.txt"] == ["hallo"]
    [version] = env.db.versions(env.job, "a.txt")
    assert (version.kind, version.size, version.saved_at) == ("changed", 5, saved_at)
    assert version.archive_path == f"{OLD}/a.txt"
    assert version.replaced_at == NOW.astimezone(timezone.utc).isoformat(timespec="seconds")


@pytest.fixture
def copies(monkeypatch):
    seen, original = [], ProtonClient.archive_many

    def archive_many(self, items, target):
        seen.append((sorted(p.rsplit("/", 1)[1] for p in items.values()), target))
        return original(self, items, target)

    monkeypatch.setattr(ProtonClient, "archive_many", archive_many)
    return seen


def test_changed_files_of_a_folder_are_copied_in_one_call(env, copies):
    (env.src / "sub/c.txt").write_text("c")
    env.run()
    assert copies == []
    for name in ("sub/b.txt", "sub/c.txt", "a.txt"):
        env.change(name, "neuer Inhalt")
    (env.src / "sub/neu.txt").write_text("n")
    assert env.run().changed == 3
    assert sorted(copies) == [(["a.txt"], OLD), (["b.txt", "c.txt"], f"{OLD}/sub")]


def test_failed_copy_prevents_upload(env):
    env.run()
    env.change("a.txt", "neuer")
    env.remote.patch(refuse_copy=[f"{NAS}/a.txt"])
    before = env.db.entries(NAS)
    result = env.run()
    assert (result.status, result.changed, result.failed) == ("ok_with_errors", 0, 1)
    assert env.remote.files[f"{NAS}/a.txt"] == ["hallo"] and env.db.entries(NAS) == before
    env.remote.patch(refuse_copy=[])
    assert env.run().changed == 1


def test_lost_index_neither_copies_nor_uploads_equal_files(env, copies, tmp_path):
    env.run()
    env.db = Database(tmp_path / "neu.sqlite")
    env.change("a.txt", "neuer")
    result = env.run()
    assert (result.new, result.changed, result.failed) == (0, 1, 0)
    assert copies == [(["a.txt"], OLD)]
    assert set(env.db.entries(NAS)) == {"a.txt", "sub/b.txt"}
    assert env.db.versions(env.job, "a.txt")[0].saved_at.startswith("20")


def test_touched_file_is_not_uploaded(env, copies):
    env.run()
    env.change("a.txt", "hallo")
    result = env.run()
    assert (result.changed, result.failed, copies) == (0, 0, [])
    env.remote.patch(broken=[NAS])  # beim nächsten Mal ist nichts mehr zu tun
    assert env.run().failed == 0


def test_failed_upload_is_retried_without_a_second_copy(env, copies):
    env.run()
    env.change("a.txt", "neuer")
    later = datetime.now() + timedelta(hours=1)
    env.remote.patch(fail={"upload": 99})
    assert env.run(now=later).failed == 1
    [version] = env.db.versions(env.job, "a.txt")
    # Der alte Stand ist noch der aktuelle und erscheint in der Oberfläche nur einmal.
    assert [i["kind"] for i in history(env.cfg, env.cfg.sources[0], env.db, ProtonClient(), "a.txt")] == ["current"]
    env.remote.patch(fail={})
    assert env.run(now=later + timedelta(minutes=10)).changed == 1
    assert len(copies) == 1 and env.db.versions(env.job, "a.txt") == [version]
    assert env.remote.files[version.archive_path] == ["hallo"]


def test_unlistable_folder_prevents_upload(env):
    env.run()
    env.change("a.txt", "neuer")
    env.remote.patch(broken=[NAS])
    assert (env.run().failed, env.remote.files[f"{NAS}/a.txt"]) == (1, ["hallo"])


def test_dry_run_changes_nothing(env):
    env.run()
    env.change("a.txt", "neuer")
    (env.src / "sub/b.txt").unlink()
    (env.src / "neu.txt").write_text("n")
    before = env.remote.files, env.remote.folders, env.db.entries(NAS)
    result = env.run(dry_run=True)
    assert result.planned == [("ins Archiv", "sub/b.txt"), ("hochladen", "neu.txt"), ("neue Version", "a.txt")]
    assert (result.status, result.new, result.deleted) == ("ok", 0, 0) and "Probelauf" in result.message
    assert (env.remote.files, env.remote.folders, env.db.entries(NAS)) == before


def test_cancel_keeps_finished_groups(env):
    def stop(progress):
        if progress.done == 1:
            raise Cancelled

    result = env.run(on_progress=stop)
    assert (result.status, result.message, result.new) == ("stopped", "Angehalten.", 1)
    assert len(env.db.entries(NAS)) == 1
    assert env.run().new == 1


@pytest.mark.parametrize("path, mounts, expected", [
    ("/nas/x/y", {"/nas/x"}, True), ("/nas/x", {"/nas"}, True), ("/nas/x/", {"/nas/x"}, True),
    ("/nas/x/y", {"/", "/anders"}, False), ("/anders", {"/anders"}, False), ("/nas2", {"/nas2"}, False),
    ("/nas/../anders", {"/anders"}, False),
])
def test_is_mounted_accepts_mount_above(monkeypatch, path, mounts, expected):
    monkeypatch.setenv("BACKUP_HUB_NAS_ROOT", "/nas/")
    monkeypatch.setattr(engine.os.path, "ismount", lambda p: p in mounts)
    assert engine.is_mounted(path) is expected


def test_deleted_file_moves_to_archive_with_all_versions(env):
    env.run()
    env.change("sub/b.txt", "neu")
    env.run(now=NOW - timedelta(days=1))
    (env.src / "sub" / "b.txt").unlink()
    assert env.run().deleted == 1
    assert [(v.kind, v.size) for v in env.db.versions(env.job, "sub/b.txt")] == [("deleted", 3), ("changed", 4)]
    assert env.remote.files[f"{GONE}/sub/b.txt"] == ["welt", "neu"]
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
        raise CloudError("fetch failed")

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
    assert env.run(now=NOW + timedelta(days=1)).changed == 1


def test_picture_without_possible_thumbnail_is_backed_up_like_any_other(env, caplog):
    env.remote.patch(no_thumbnail=["bild.tif", "allein.tif"])
    env.change("bild.tif", "eins")
    (env.src / "tief").mkdir()
    env.change("tief/allein.tif", "zwei")
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok", 4, 0)
    env.change("bild.tif", "eins, bearbeitet")
    result = env.run()
    assert (result.status, result.changed, result.failed) == ("ok", 1, 0)
    assert env.remote.files[f"{NAS}/bild.tif"][-1] == "eins, bearbeitet"
    assert [v[-1] for path, v in env.remote.files.items() if path.startswith(ARCHIV)] == ["eins"]
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    assert env.run().new == 0


def test_network_loss_during_run_aborts_instead_of_trying_every_file(env, monkeypatch):
    sessions, uploads = iter([True]), []

    def check_session(self):
        if next(sessions, False):
            return True
        raise CloudError("fetch failed")

    def upload(self, local, remote_dir):
        uploads.append(local.name)
        raise CloudError("fetch failed")

    monkeypatch.setattr(ProtonClient, "check_session", check_session)
    monkeypatch.setattr(ProtonClient, "upload", upload)
    result = env.run()
    assert result.status == "failed" and "nicht erreichbar" in result.message
    assert uploads == ["a.txt"] * engine.RETRIES


def test_source_loss_during_run_aborts(env, monkeypatch):
    def upload(self, local, remote_dir):
        shutil.rmtree(env.src, ignore_errors=True)
        raise CloudError("file not readable")

    monkeypatch.setattr(ProtonClient, "upload", upload)
    result = env.run()
    assert (result.status, result.failed) == ("failed", 1)
    assert "Quelle fehlt" in result.message


def test_unsupported_name_fails_without_retries(env, monkeypatch):
    (env.src / "{x,y}.txt").write_text("x")
    monkeypatch.setattr(engine, "time", SimpleNamespace(sleep=lambda s: pytest.fail("unnötige Wiederholung")))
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


@pytest.mark.parametrize("keep_days, survivors", [
    (0, ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "2026-12-22_04-00-00", "notizen"]),
    (90, ["2026-12-01_03-00-00", "2026-12-22_04-00-00", "notizen"]),
    (1, ["2026-12-22_04-00-00", "notizen"])])
def test_retention_per_job(env, keep_days, survivors):
    names = ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "2026-12-22_04-00-00", "notizen"]
    other = f"{ARCHIV}/anderer/2026-01-01_03-00-00"
    for name in names:
        env.remote.put(f"{ARCHIV}/docs/{name}/a.txt", "x")
        env.db.add_version(env.job, "a.txt", saved_at="", replaced_at=name, size=1, kind="changed",
                           archive_path=f"{ARCHIV}/docs/{name}/a.txt")
    env.remote.folder(other)
    env.cfg.sources[0].keep_days = keep_days
    env.run()
    folders = [f for f in env.remote.folders if f.startswith(f"{ARCHIV}/docs/")]
    assert sorted(f.rsplit("/", 1)[1] for f in folders) == survivors
    assert sorted(v.replaced_at for v in env.db.versions(env.job, "a.txt")) == survivors
    assert other in env.remote.folders


def test_deleted_files_expire_in_their_own_folder(env):
    env.cfg.sources[0].keep_days = 5
    env.run()
    (env.src / "sub/b.txt").unlink()
    env.run()
    assert env.remote.files[f"{GONE}/sub/b.txt"] == ["welt"]
    env.run(now=NOW + timedelta(days=4))
    assert f"{GONE}/sub/b.txt" in env.remote.files
    env.run(now=NOW + timedelta(days=6))
    assert f"{GONE}/sub/b.txt" not in env.remote.files and env.db.versions(env.job, "sub/b.txt") == []


def before_split(env):
    """Der Stand bis 0.9.1: Geändertes und Gelöschtes zusammen in archive."""
    env.run()
    env.cfg.archive_root = env.cfg.deleted_root = FORMER
    env.change("a.txt", "neuer")
    (env.src / "sub/b.txt").unlink()
    env.run()
    env.cfg.archive_root, env.cfg.deleted_root = ARCHIV, WEG
    return f"{FORMER}/docs/{OLD.rsplit('/', 1)[1]}"


def test_versions_in_the_former_archive_stay_until_they_expire(env):
    old = before_split(env)
    foreign = f"{FORMER}/docs/2026-01-01_03-00-00"  # nicht von diesem Job verzeichnet
    env.remote.put(f"{foreign}/x.txt", "x")
    env.cfg.sources[0].keep_days = 5
    env.run(now=NOW + timedelta(days=4))
    assert {f"{old}/a.txt", f"{old}/sub/b.txt"} <= set(env.remote.files)
    assert len(env.db.versions_below(env.job, "")) == 2
    env.run(now=NOW + timedelta(days=6))
    assert not [p for p in env.remote.files if p.startswith(old)] and f"{foreign}/x.txt" in env.remote.files
    assert env.db.versions_below(env.job, "") == []


@pytest.mark.parametrize("keep_days", [0, 90])
def test_archive_removed_by_hand_leaves_the_list_too(env, keep_days):
    before_split(env)
    env.cfg.sources[0].keep_days = keep_days
    env.change("a.txt", "dritte")
    env.run(now=NOW + timedelta(days=1))
    assert len(env.db.versions_below(env.job, "")) == 3
    env.remote.drop(FORMER)
    assert env.run(now=NOW + timedelta(days=2)).status == "ok"
    assert [v.archive_path for v in env.db.versions_below(env.job, "")] == [f"{ARCHIV}/docs/2026-12-24_03-00-00/a.txt"]


def test_unclear_answer_does_not_empty_the_list(env, monkeypatch):
    """Weder ein Fehler beim Auflisten noch ein Konto ohne den Backup-Ordner heißt, dass das Archiv gelöscht wurde."""
    before_split(env)
    nodes = ProtonClient._nodes

    def broken(self, path):
        if path.startswith(FORMER):
            raise CloudError("fetch failed")
        return nodes(self, path)

    with monkeypatch.context() as m:
        m.setattr(ProtonClient, "_nodes", broken)
        assert env.run().status == "ok"
    assert len(env.db.versions_below(env.job, "")) == 2
    env.remote.drop("/my-files/backup")
    env.run()
    assert len(env.db.versions_below(env.job, "")) == 2
    (env.src / "neu.txt").write_text("legt den Ordner des Jobs neu an")
    assert env.run(now=NOW + timedelta(days=1)).new == 1
    assert len(env.db.versions_below(env.job, "")) == 2


def test_version_missing_in_the_archive_is_saved_again(env):
    """Der Upload scheiterte nach der Kopie, dann löscht jemand das Archiv: Die alte Fassung darf nicht ungesichert überschrieben werden."""
    env.run()
    env.change("a.txt", "neuer")
    env.remote.patch(fail={"upload": 99})
    env.run()
    assert env.remote.files[f"{OLD}/a.txt"] == ["hallo"]
    env.remote.drop(ARCHIV)
    env.remote.patch(fail={})
    assert env.run(now=NOW + timedelta(days=1)).changed == 1
    assert env.remote.files[f"{ARCHIV}/docs/2026-12-24_03-00-00/a.txt"] == ["hallo"]


def test_progress_reports_start_and_end(env):
    seen = []
    env.run(on_progress=seen.append)
    assert (seen[0].total, seen[0].done, seen[-1].done) == (2, 0, 2)


# --- Filen: verschieben statt kopieren, keine Prüfsummen, kein Unterschied zwischen Groß- und Kleinschreibung

FNAS, FOLD = "/backup/nas/docs", "/backup/alte-versionen/docs/2026-12-23_03-00-00"
FGONE = "/backup/geloeschte-versionen/docs/2026-12-23_03-00-00"
FKEY = f"filen:{FNAS}"


@pytest.fixture
def fenv(tmp_path, filen_cloud, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    env = Env(tmp_path, filen_cloud)
    env.cfg.sources[0].cloud = "filen"

    def run(**kwargs):
        with FilenClient() as client:
            return run_backup(env.cfg, env.db, client, LOG, **({"now": NOW} | kwargs))

    env.run = run
    return env


def test_filen_first_and_second_run(fenv):
    (fenv.src / "leer.txt").touch()
    assert (fenv.run().new, set(fenv.remote.files)) == (3, {f"{FNAS}/a.txt", f"{FNAS}/leer.txt", f"{FNAS}/sub/b.txt"})
    assert set(fenv.db.entries(FKEY)) == {"a.txt", "leer.txt", "sub/b.txt"}
    result = fenv.run()
    assert (result.status, result.new, result.changed, result.deleted) == ("ok", 0, 0, 0)


def test_filen_moves_old_version_before_upload(fenv):
    fenv.run()
    fenv.change("a.txt", "neuer")
    assert fenv.run().changed == 1
    assert fenv.remote.files[f"{FOLD}/a.txt"] == ["hallo"] and fenv.remote.files[f"{FNAS}/a.txt"] == ["neuer"]
    [version] = fenv.db.versions(fenv.job, "a.txt")
    assert (version.kind, version.size, version.archive_path) == ("changed", 5, f"{FOLD}/a.txt")
    (fenv.src / "sub/b.txt").unlink()
    assert fenv.run().deleted == 1
    assert fenv.remote.files[f"{FGONE}/sub/b.txt"] == ["welt"] and fenv.remote.trashed == {}


def test_filen_keeps_file_when_archive_fails(fenv):
    fenv.run()
    fenv.change("a.txt", "neuer")
    fenv.remote.patch(refuse=[f"{FNAS}/a.txt"])
    before = fenv.db.entries(FKEY)
    assert fenv.run().failed == 1
    assert fenv.remote.files[f"{FNAS}/a.txt"] == ["hallo"] and fenv.db.entries(FKEY) == before


def test_filen_upload_fails_after_move(fenv):
    fenv.run()
    fenv.change("a.txt", "neuer")
    fenv.remote.patch(fail={"PUT": 99})
    assert fenv.run().failed == 1
    assert f"{FNAS}/a.txt" not in fenv.remote.files and fenv.remote.files[f"{FOLD}/a.txt"] == ["hallo"]
    fenv.remote.patch(fail={})
    assert fenv.run(now=NOW + timedelta(days=1)).changed == 1
    assert len(fenv.db.versions(fenv.job, "a.txt")) == 1 and fenv.remote.files[f"{FNAS}/a.txt"] == ["neuer"]


def test_filen_known_file_is_not_uploaded_again(fenv, tmp_path):
    fenv.run()
    before = fenv.remote.uids
    fenv.db = Database(tmp_path / "neu.sqlite")
    result = fenv.run()
    assert (result.status, result.new, result.changed) == ("ok", 0, 0) and fenv.remote.uids == before
    assert set(fenv.db.entries(FKEY)) == {"a.txt", "sub/b.txt"}


def test_filen_second_change_within_a_second_is_saved(fenv):
    """Ohne Prüfsumme sehen beide Fassungen in der Cloud gleich aus, der Index weiß es aber besser."""
    path = fenv.src / "a.txt"
    os.utime(path, (1700000000.2, 1700000000.2))
    fenv.run()
    path.write_text("HALLO")
    os.utime(path, (1700000000.9, 1700000000.9))
    assert fenv.run().changed == 1
    assert fenv.remote.files[f"{FNAS}/a.txt"] == ["HALLO"] and fenv.remote.files[f"{FOLD}/a.txt"] == ["hallo"]


def test_case_twins_first_is_saved_second_reported(fenv, caplog):
    (fenv.src / "A.txt").write_text("anderer Inhalt")
    result = fenv.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 2, 1)
    assert fenv.remote.files == {f"{FNAS}/A.txt": ["anderer Inhalt"], f"{FNAS}/sub/b.txt": ["welt"]}
    assert "a.txt" in caplog.text and "Groß- und Kleinschreibung" in caplog.text
    assert ("übersprungen", "a.txt") in fenv.run(dry_run=True).planned


def test_case_twin_of_indexed_file_never_replaces_it(fenv):
    fenv.run()
    (fenv.src / "A.txt").write_text("Zwilling")
    (fenv.src / "SUB").mkdir()
    (fenv.src / "SUB" / "b.txt").write_text("Zwilling")
    assert fenv.run().failed == 2
    assert fenv.remote.files == {f"{FNAS}/a.txt": ["hallo"], f"{FNAS}/sub/b.txt": ["welt"]}
    (fenv.src / "a.txt").unlink()
    result = fenv.run()  # jetzt ist der Platz frei
    assert (result.deleted, result.new, result.failed) == (1, 1, 1)
    assert fenv.remote.files[f"{FNAS}/A.txt"] == ["Zwilling"] and fenv.remote.files[f"{FGONE}/a.txt"] == ["hallo"]


def test_case_rename_of_folder_keeps_old_versions(fenv):
    fenv.run()
    os.rename(fenv.src / "sub", fenv.src / "Sub")
    fenv.change("Sub/b.txt", "neu")
    assert (fenv.run().status, fenv.remote.files[f"{FGONE}/sub/b.txt"]) == ("ok", ["welt"])
    assert [v for p, v in fenv.remote.files.items() if p.lower() == f"{FNAS}/sub/b.txt"] == [["neu"]]
    assert fenv.run().status == "ok"


def test_lost_index_and_case_rename_still_keep_the_old_version(fenv, tmp_path):
    fenv.run()
    os.rename(fenv.src / "a.txt", fenv.src / "A.txt")
    fenv.change("A.txt", "neu")
    fenv.db = Database(tmp_path / "neu.sqlite")
    assert fenv.run().status == "ok"
    assert fenv.remote.files[f"{FOLD}/a.txt"] == ["hallo"] and fenv.remote.files[f"{FNAS}/A.txt"] == ["neu"]
    [version] = fenv.db.versions(fenv.job, "A.txt")
    assert version.archive_path == f"{FOLD}/a.txt"


def test_filen_cleanup_uses_the_trash(fenv):
    fenv.run()
    fenv.change("a.txt", "neuer")
    fenv.run()
    fenv.run(now=NOW + timedelta(days=100))
    assert f"{FOLD}/a.txt" in fenv.remote.trashed and fenv.db.versions(fenv.job, "a.txt") == []


def test_filen_keeps_deleted_files_apart(fenv):
    fenv.run()
    fenv.change("a.txt", "neuer")
    (fenv.src / "sub/b.txt").unlink()
    fenv.run()
    assert (fenv.remote.files[f"{FOLD}/a.txt"], fenv.remote.files[f"{FGONE}/sub/b.txt"]) == (["hallo"], ["welt"])
    fenv.run(now=NOW + timedelta(days=100))
    assert set(fenv.remote.files) == {f"{FNAS}/a.txt"} and fenv.db.versions_below(fenv.job, "") == []


def test_filen_without_login_changes_nothing(fenv, tmp_path):
    (tmp_path / "filen" / ".filen-cli-auth-config").unlink()
    result = fenv.run()
    assert result.status == "failed" and "Anmeldung bei Filen" in result.message


def test_case_twins_do_not_matter_for_proton(env):
    (env.src / "A.txt").write_text("anderer Inhalt")
    assert env.run().new == 3


def test_versions_are_listed_even_if_the_run_ends_while_archiving(fenv, monkeypatch):
    """Eine Datei zieht um, eine andere scheitert, und dann ist die Cloud weg: Die umgezogene Fassung muss auffindbar bleiben."""
    fenv.change("b.txt", "bleibt")
    fenv.run()
    fenv.change("a.txt", "neu a"), fenv.change("b.txt", "neu b")
    archive_many = FilenClient.archive_many

    def archive(self, items, folder):
        first, *rest = items
        assert items[first].endswith("/a.txt")
        moved = archive_many(self, {uid: items[uid] for uid in rest}, folder)
        monkeypatch.setattr(FilenClient, "check_session", lambda self: (_ for _ in ()).throw(CloudError("Netz weg")))
        return moved | {first: "Fehler"}

    monkeypatch.setattr(FilenClient, "archive_many", archive)
    assert fenv.run(now=NOW + timedelta(days=1)).status == "failed"
    [version] = fenv.db.versions(fenv.job, "b.txt")
    assert fenv.remote.files[version.archive_path] == ["bleibt"]
