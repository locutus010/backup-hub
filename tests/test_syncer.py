import logging
import os
import shutil
import threading
import unicodedata
from datetime import datetime

import pytest

from backup_hub import engine, syncer
from backup_hub.config import Config, SyncPair
from backup_hub.db import Database
from backup_hub.cloud import CloudError
from backup_hub.filen import FilenClient
from backup_hub.proton import ProtonClient
from backup_hub.syncer import run_sync

NOW = datetime(2026, 12, 23, 12, 0, 0)
STAMP = "2026-12-23_12-00-00"
C = "/my-files/S"
OLD, NEW = 1760000000.0, 1770000000.0


class Env:
    def __init__(self, tmp_path, remote):
        self.nas = tmp_path / "nas"
        self.nas.mkdir()
        self.remote = remote
        self.cfg = Config(sync=[SyncPair("s", str(self.nas), C, require_mount=False)])
        self.db = Database(tmp_path / "index.sqlite")

    def run(self, **kwargs):
        return run_sync(self.cfg, self.db, ProtonClient(), logging.getLogger("test"), **({"now": NOW} | kwargs))

    def write(self, name, text, mtime=OLD):
        path = self.nas / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (mtime, mtime))

    def local(self):
        """{Pfad: Inhalt} ohne den Arbeitsordner."""
        return {p.relative_to(self.nas).as_posix(): p.read_text() for p in sorted(self.nas.rglob("*"))
                if p.is_file() and not p.is_symlink() and ".backup-hub" not in p.parts}

    def cloud(self):
        return {p[len(C) + 1:]: v[-1] for p, v in self.remote.files.items() if p.startswith(C + "/")}

    def local_folders(self):
        return {p.relative_to(self.nas).as_posix() for p in self.nas.rglob("*")
                if p.is_dir() and ".backup-hub" not in p.parts}

    def cloud_folders(self):
        return {p[len(C) + 1:] for p in self.remote.folders if p.startswith(C + "/")}

    def both(self):
        return self.local(), self.cloud()

    def settled(self, expected=None):
        """Beide Seiten sind gleich, und ein weiterer Lauf hat nichts zu tun."""
        assert self.local() == self.cloud()
        assert self.local_folders() == self.cloud_folders()
        if expected is not None:
            assert self.local() == expected
        assert counts(self.run()) == (0, 0, 0, 0, 0, 0)
        assert not (self.nas / ".backup-hub" / "tmp").exists()


def counts(r):
    return r.uploaded, r.downloaded, r.deleted_local, r.deleted_remote, r.conflicts, r.failed


@pytest.fixture
def fresh(tmp_path, remote, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    return Env(tmp_path, remote)


@pytest.fixture
def env(fresh):
    fresh.write("a.txt", "A")
    fresh.write("sub/b.txt", "B")
    assert fresh.run().status == "ok"
    return fresh


def test_first_run_merges_without_deleting(fresh, remote):
    fresh.write("n/n.txt", "nas")
    fresh.write("g.txt", "gleich")
    remote.put(f"{C}/c/c.txt", "cloud")
    remote.put(f"{C}/g.txt", "gleich")
    assert counts(fresh.run()) == (1, 1, 0, 0, 0, 0)
    fresh.settled({"n/n.txt": "nas", "c/c.txt": "cloud", "g.txt": "gleich"})


def test_changes_travel_both_ways(env, remote):
    env.write("a.txt", "A2", NEW)
    remote.put(f"{C}/sub/b.txt", "B2", NEW)
    assert counts(env.run()) == (1, 1, 0, 0, 0, 0)
    assert (env.nas / "sub/b.txt").stat().st_mtime == NEW
    env.settled({"a.txt": "A2", "sub/b.txt": "B2"})


def test_picture_without_possible_thumbnail_is_synced(env, remote):
    remote.patch(no_thumbnail=["bild.tif"])
    env.write("bild.tif", "eins")
    assert env.run().uploaded == 1
    assert env.cloud()["bild.tif"] == "eins"
    env.settled()


def test_deletions_travel_both_ways(env, remote):
    (env.nas / "a.txt").unlink()
    remote.drop(f"{C}/sub")
    env.write("bleibt.txt", "x")
    assert counts(env.run()) == (1, 0, 1, 1, 0, 0)
    assert remote.trashed == {f"{C}/a.txt": ["A"]}
    assert (env.nas / f".backup-hub/papierkorb/{STAMP}/sub/b.txt").read_text() == "B"
    assert not (env.nas / "sub").exists()
    env.settled({"bleibt.txt": "x"})


def test_deleted_local_folder_disappears_in_cloud(env, remote):
    shutil.rmtree(env.nas / "sub")
    assert counts(env.run()) == (0, 0, 0, 1, 0, 0)
    env.settled({"a.txt": "A"})


def test_change_beats_deletion_in_cloud(env, remote):
    env.write("sub/b.txt", "B2", NEW)
    remote.drop(f"{C}/sub")
    assert counts(env.run()) == (1, 0, 0, 0, 0, 0)
    env.settled({"a.txt": "A", "sub/b.txt": "B2"})


def test_change_beats_deletion_on_nas(env, remote):
    shutil.rmtree(env.nas / "sub")
    remote.put(f"{C}/sub/b.txt", "B2", NEW)
    assert counts(env.run()) == (0, 1, 0, 0, 0, 0)
    env.settled({"a.txt": "A", "sub/b.txt": "B2"})


@pytest.mark.parametrize("nas_time, cloud_time, winner, loser", [(NEW, OLD, "NAS", "CLOUD"), (OLD, NEW, "CLOUD", "NAS")])
def test_conflict_keeps_both(env, remote, nas_time, cloud_time, winner, loser):
    env.write("a.txt", "NAS", nas_time)
    remote.put(f"{C}/a.txt", "CLOUD", cloud_time)
    result = env.run()
    assert result.conflicts == 1 and "Konflikt" in result.message
    env.settled({"a.txt": winner, "a (Konflikt 2026-12-23).txt": loser, "sub/b.txt": "B"})


def test_conflict_on_first_run(fresh, remote):
    fresh.write("x", "NAS", NEW)
    remote.put(f"{C}/x", "CLOUD", OLD)
    assert fresh.run().conflicts == 1
    fresh.settled({"x": "NAS", "x (Konflikt 2026-12-23)": "CLOUD"})


def test_conflict_name_already_taken(env, remote):
    remote.put(f"{C}/a (Konflikt 2026-12-23).txt", "alt")
    env.write("a.txt", "NAS", NEW)
    remote.put(f"{C}/a.txt", "CLOUD", OLD)
    assert env.run().conflicts == 1
    env.settled({"a.txt": "NAS", "a (Konflikt 2026-12-23).txt": "alt",
                 "a (Konflikt 2026-12-23 2).txt": "CLOUD", "sub/b.txt": "B"})


def test_touched_file_is_not_transferred(env, monkeypatch):
    os.utime(env.nas / "a.txt", (NEW, NEW))
    assert counts(env.run()) == (0, 0, 0, 0, 0, 0)
    monkeypatch.setattr(syncer, "file_sha1", lambda path: pytest.fail("erneut gelesen"))
    env.run()


def test_empty_folders_travel(env, remote):
    (env.nas / "leer").mkdir()
    remote.folder(f"{C}/wolke/tief")
    env.run()
    assert env.local_folders() == env.cloud_folders() == {"sub", "leer", "wolke", "wolke/tief"}
    (env.nas / "leer").rmdir()
    remote.drop(f"{C}/wolke")
    env.run()
    assert env.local_folders() == env.cloud_folders() == {"sub"}
    env.settled()


def test_deleted_folder_with_new_file_stays(env, remote):
    remote.drop(f"{C}/sub")
    env.write("sub/neu.txt", "N")
    assert counts(env.run()) == (1, 0, 1, 0, 0, 0)
    env.settled({"a.txt": "A", "sub/neu.txt": "N"})


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("case, text", [("mount", "Mount fehlt"), ("nas", "leer"), ("cloud", "leer"), ("weg", "fehlt")])
def test_missing_mount_or_empty_side_aborts(env, remote, case, text, force):
    if case == "mount":
        env.cfg.sync[0].require_mount = True
    elif case == "nas":
        for name in ("a.txt", "sub/b.txt"):
            (env.nas / name).unlink()
    elif case == "cloud":
        remote.patch(files={})
    else:
        remote.drop(C)
    before = env.both()
    result = env.run(force=force)
    assert result.status == "failed" and text in result.message
    assert env.both() == before


def test_listing_error_changes_nothing(env, remote):
    env.write("neu.txt", "x")
    remote.patch(broken=[f"{C}/sub"])
    before = env.both()
    result = env.run()
    assert result.status == "failed" and "nicht vollständig" in result.message
    assert env.both() == before


def test_unreadable_nas_folder_changes_nothing(env):
    env.write("neu.txt", "x")
    (env.nas / "sub").chmod(0)
    cloud = env.cloud()
    try:
        result = env.run()
    finally:
        (env.nas / "sub").chmod(0o755)
    assert result.status == "failed" and "nicht lesbar" in result.message
    assert env.cloud() == cloud


@pytest.mark.parametrize("total, deleted, stops", [(60, 51, True), (40, 11, True), (300, 50, False), (5, 2, False), (40, 10, False)])
def test_brake(fresh, total, deleted, stops):
    for i in range(total):
        fresh.write(f"f{i}", str(i))
    fresh.run()
    for i in range(deleted):
        (fresh.nas / f"f{i}").unlink()
    result = fresh.run()
    if stops:
        assert result.status == "failed" and "--force" in result.message
        assert len(fresh.cloud()) == total
        result = fresh.run(force=True)
    assert result.deleted_remote == deleted
    assert len(fresh.cloud()) == total - deleted


def test_brake_stops_all_pairs_before_any_change(env, tmp_path, remote):
    other = tmp_path / "zwei"
    other.mkdir()
    for i in range(20):
        (other / f"f{i}").write_text(str(i))
    env.cfg.sync.append(SyncPair("zwei", str(other), "/my-files/Zwei", require_mount=False))
    env.run()
    env.write("neu.txt", "x")
    for i in range(12):
        (other / f"f{i}").unlink()
    assert env.run().status == "failed"
    assert "neu.txt" not in env.cloud()


def test_dry_run_changes_nothing(env, remote, caplog):
    env.write("hoch.txt", "x")
    remote.put(f"{C}/runter.txt", "y")
    (env.nas / "a.txt").unlink()
    remote.drop(f"{C}/sub")
    before, state = env.both(), env.db.sync_entries(syncer.pair_key(env.cfg.sync[0]))
    with caplog.at_level(logging.INFO):
        result = env.run(dry_run=True)
    assert counts(result) == (0, 0, 0, 0, 0, 0) and "Probelauf" in result.message
    for line in ("hochladen: hoch.txt", "herunterladen: runter.txt", "in der Cloud löschen: a.txt",
                 "auf dem NAS löschen: sub/b.txt"):
        assert line in caplog.text
    assert env.both() == before
    assert env.db.sync_entries(syncer.pair_key(env.cfg.sync[0])) == state
    assert not (env.nas / ".backup-hub").exists()


def test_unclear_entries_are_never_deleted(env, remote):
    (env.nas / "a.txt").unlink()
    (env.nas / "a.txt").symlink_to("/etc/hostname")
    remote.drop(f"{C}/sub/b.txt")
    remote.patch(raw_nodes={f"{C}/sub": [{"uid": "u", "name": {"ok": False}, "type": "file"}]})
    assert counts(env.run()) == (0, 0, 0, 0, 0, 0)
    assert env.local() == {"sub/b.txt": "B"} and env.cloud() == {"a.txt": "A"}
    assert (env.nas / "a.txt").is_symlink()


def test_undecryptable_folder_protects_everything_below(env, remote):
    env.write("sub/tief/c.txt", "C")
    env.run()
    remote.drop(f"{C}/sub/tief")
    remote.patch(raw_nodes={f"{C}/sub": [{"uid": "u", "name": {"ok": False}, "type": "folder"}]})
    assert env.run().deleted_local == 0
    assert "sub/tief/c.txt" in env.local()


def test_file_versus_folder_is_left_alone(env, remote):
    (env.nas / "a.txt").unlink()
    env.write("a.txt/innen.txt", "x")
    before = env.both()
    assert counts(env.run()) == (0, 0, 0, 0, 0, 0)
    assert env.both() == before


def test_local_edit_during_download_survives(env, remote, monkeypatch):
    remote.put(f"{C}/a.txt", "CLOUD", OLD + 5)
    original = ProtonClient.download_many

    def download_many(self, paths, folder):
        original(self, paths, folder)
        env.write("a.txt", "GERADE GETIPPT", NEW)

    monkeypatch.setattr(ProtonClient, "download_many", download_many)
    result = env.run()
    assert (result.downloaded, result.failed) == (0, 1)
    assert env.local()["a.txt"] == "GERADE GETIPPT"
    monkeypatch.setattr(ProtonClient, "download_many", original)
    assert env.run().conflicts == 1
    env.settled({"a.txt": "GERADE GETIPPT", "a (Konflikt 2026-12-23).txt": "CLOUD", "sub/b.txt": "B"})


def test_file_appearing_during_download_survives(env, remote, monkeypatch):
    remote.put(f"{C}/neu.txt", "CLOUD")
    original = ProtonClient.download_many

    def download_many(self, paths, folder):
        original(self, paths, folder)
        env.write("neu.txt", "NAS")

    monkeypatch.setattr(ProtonClient, "download_many", download_many)
    assert env.run().failed == 1
    assert env.local()["neu.txt"] == "NAS"


def test_local_edit_just_before_trashing_survives(env, remote):
    remote.drop(f"{C}/a.txt")

    def edit(progress):
        if progress.done == 0:
            env.write("a.txt", "GERADE GETIPPT", NEW)

    result = env.run(on_progress=edit)
    assert (result.deleted_local, result.failed) == (0, 1)
    env.run()
    env.settled({"a.txt": "GERADE GETIPPT", "sub/b.txt": "B"})


def test_file_back_on_nas_is_not_trashed_in_cloud(env, remote):
    (env.nas / "a.txt").unlink()

    def save_again(progress):
        if progress.done == 0:
            env.write("a.txt", "neu gespeichert", NEW)

    result = env.run(on_progress=save_again)
    assert (result.deleted_remote, result.failed) == (0, 0)
    assert remote.trashed == {}
    assert counts(env.run()) == (1, 0, 0, 0, 0, 0)
    env.settled({"a.txt": "neu gespeichert", "sub/b.txt": "B"})


def test_corrupt_download_is_rejected(env, remote, monkeypatch):
    remote.put(f"{C}/a.txt", "A2", NEW)
    original = ProtonClient.download_many

    def download_many(self, paths, folder):
        original(self, paths, folder)
        (folder / "a.txt").write_text("kaputt")

    monkeypatch.setattr(ProtonClient, "download_many", download_many)
    result = env.run()
    assert (result.status, result.downloaded, result.failed) == ("ok_with_errors", 0, 1)
    assert env.local()["a.txt"] == "A"


def test_missing_checksum_is_compared_by_content(fresh, remote):
    fresh.write("gleich", "xx")
    fresh.write("anders", "xx", NEW)
    remote.put(f"{C}/gleich", "xx")
    remote.put(f"{C}/anders", "yy", OLD)
    remote.patch(no_sha1=[f"{C}/gleich", f"{C}/anders"])
    assert counts(fresh.run()) == (0, 0, 0, 0, 1, 0)
    assert fresh.local() == fresh.cloud() == {"gleich": "xx", "anders": "xx", "anders (Konflikt 2026-12-23)": "yy"}


def test_failed_trash_keeps_state(env, remote):
    (env.nas / "a.txt").unlink()
    remote.patch(refuse=[f"{C}/a.txt"])
    result = env.run()
    assert (result.deleted_remote, result.failed) == (0, 1)
    remote.patch(refuse=[])
    assert env.run().deleted_remote == 1
    env.settled({"sub/b.txt": "B"})


@pytest.mark.parametrize("stop_at", [1, 2, 3, 4])
def test_interrupted_run_continues_cleanly(env, remote, stop_at):
    env.write("a.txt", "A2", NEW)
    env.write("x/neu.txt", "N")
    remote.put(f"{C}/y/wolke.txt", "W")
    remote.drop(f"{C}/sub")

    def stop(progress):
        if progress.done == stop_at:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        env.run(on_progress=stop)
    result = env.run()
    assert (result.status, result.conflicts, result.failed) == ("ok", 0, 0)
    env.settled({"a.txt": "A2", "x/neu.txt": "N", "y/wolke.txt": "W"})


def test_changed_paths_start_fresh(env):
    env.cfg.sync[0].remote_path = "/my-files/Anders"
    assert counts(env.run()) == (2, 0, 0, 0, 0, 0)
    assert env.local() == env.cloud() == {"a.txt": "A", "sub/b.txt": "B"}


def test_local_trash_expires(env, tmp_path):
    trash = env.nas / ".backup-hub" / "papierkorb"
    for name in ("2026-11-22_11-00-00", "2026-11-24_12-00-00", "eigenes"):
        (trash / name).mkdir(parents=True)
        (trash / name / "x").write_text("x")
    env.run()
    assert {p.name for p in trash.iterdir()} == {"2026-11-24_12-00-00", "eigenes"}


@pytest.mark.parametrize("days, survivors", [
    (30, {"12-22", "12-13", "11-23"}),  # Vorgabe; genau 30 Tage alt bleibt noch
    (1, {"12-22"}), (9, {"12-22"}), (10, {"12-22", "12-13"}), (400, {"12-22", "12-13", "11-23", "2025"}),
    (0, {"12-22", "12-13", "11-23", "2025"}),  # nie automatisch
    (-5, {"12-22", "12-13", "11-23", "2025"}), (10**12, {"12-22", "12-13", "11-23", "2025"}),  # von Hand in die Datei geschrieben
])
def test_local_trash_is_kept_as_long_as_the_job_says(env, days, survivors):
    trash = env.nas / ".backup-hub" / "papierkorb"
    folders = {"12-22": "2026-12-22_12-00-00", "12-13": "2026-12-13_12-00-00", "11-23": "2026-11-23_12-00-00", "2025": "2025-12-23_12-00-00"}
    for name in folders.values():
        (trash / name).mkdir(parents=True)
        (trash / name / "x").write_text("x")
    env.cfg.sync[0].trash_days = days
    assert env.run().status == "ok"
    assert {p.name for p in trash.iterdir()} == {folders[s] for s in survivors}


def test_dry_run_leaves_the_trash_alone(env):
    old = env.nas / ".backup-hub/papierkorb/2025-01-01_12-00-00"
    old.mkdir(parents=True)
    env.run(dry_run=True)
    assert old.exists()


def test_network_loss_aborts(env, remote, monkeypatch):
    remote.put(f"{C}/c1/x", "1")
    remote.put(f"{C}/c2/x", "2")
    sessions, calls = iter([True]), []

    def check_session(self):
        if next(sessions, False):
            return True
        raise CloudError("fetch failed")

    def download_many(self, paths, folder):
        calls.append(paths)
        raise CloudError("fetch failed")

    monkeypatch.setattr(ProtonClient, "check_session", check_session)
    monkeypatch.setattr(ProtonClient, "download_many", download_many)
    result = env.run()
    assert result.status == "failed" and "nicht erreichbar" in result.message
    assert len(calls) == engine.RETRIES
    assert env.local() == {"a.txt": "A", "sub/b.txt": "B"}


def test_conflict_with_failing_upload_creates_only_one_copy(env, remote):
    env.write("a.txt", "NAS", NEW)
    remote.put(f"{C}/a.txt", "CLOUD", OLD)
    remote.patch(fail={"upload": 999})
    for _ in range(3):
        assert env.run().failed > 0
    assert env.local() == {"a.txt": "NAS", "a (Konflikt 2026-12-23).txt": "CLOUD", "sub/b.txt": "B"}
    remote.patch(fail={})
    assert env.run().conflicts == 0
    env.settled({"a.txt": "NAS", "a (Konflikt 2026-12-23).txt": "CLOUD", "sub/b.txt": "B"})


def test_nas_unmounted_during_download_forgets_nothing_wrong(env, remote, monkeypatch):
    remote.put(f"{C}/neu/x.txt", "X")
    original, device = ProtonClient.download_many, syncer._device

    def download_many(self, paths, folder):
        original(self, paths, folder)
        monkeypatch.setattr(syncer, "_device", lambda path: -1)  # anderer Datenträger am selben Pfad

    monkeypatch.setattr(ProtonClient, "download_many", download_many)
    result = env.run()
    assert (result.status, result.downloaded) == ("failed", 0) and "umgehängt" in result.message
    assert "neu/x.txt" not in env.db.sync_entries(syncer.pair_key(env.cfg.sync[0]))
    monkeypatch.setattr(syncer, "_device", device)
    monkeypatch.setattr(ProtonClient, "download_many", original)
    assert counts(env.run()) == (0, 1, 0, 0, 0, 0)


def test_name_the_cli_cannot_upload_is_reported(env):
    env.write("{x,y}.txt", "x")
    env.write("gut.txt", "g")
    assert counts(env.run()) == (1, 0, 0, 0, 0, 1)


def test_changed_file_with_other_unicode_form_updates_the_same_cloud_file(fresh, remote):
    remote.put(f"{C}/ä/ö.txt", "1", OLD)
    nfd = unicodedata.normalize("NFD", "ä/ö.txt")
    fresh.write(nfd, "1")
    assert counts(fresh.run()) == (0, 0, 0, 0, 0, 0)
    fresh.write(nfd, "2", NEW)
    assert counts(fresh.run()) == (1, 0, 0, 0, 0, 0)
    assert fresh.cloud() == {"ä/ö.txt": "2"}
    remote.put(f"{C}/ä/ö.txt", "3", NEW + 9)
    assert counts(fresh.run()) == (0, 1, 0, 0, 0, 0)
    assert fresh.local() == {nfd: "3"}


def test_work_dir_must_not_be_a_symlink(env, tmp_path):
    (tmp_path / "fremd").mkdir()
    (env.nas / ".backup-hub").symlink_to(tmp_path / "fremd")
    result = env.run()
    assert result.status == "failed" and ".backup-hub" in result.message


def test_pattern_characters_and_umlauts_travel(env, remote):
    env.write("Größe [1]/ä* b?.txt", "x")
    remote.put(f"{C}/Wolke {{1}}/-ü [2] *?.txt", "y")
    assert counts(env.run()) == (1, 1, 0, 0, 0, 0)
    env.settled()


def test_approval_covers_only_shown_deletions(fresh):
    for i in range(20):
        fresh.write(f"f{i}", str(i))
    fresh.run()
    for i in range(12):
        (fresh.nas / f"f{i}").unlink()
    shown = fresh.run()
    assert shown.blocked and len(shown.planned) == 12 and shown.deleted_remote == 0
    (fresh.nas / "f12").unlink()
    again = fresh.run(approved=set(shown.planned))
    assert again.blocked and len(again.planned) == 13 and len(fresh.cloud()) == 20
    fresh.write("f12", "12")
    fresh.write("f0", "0")  # eine Löschung weniger ist in Ordnung
    result = fresh.run(approved=set(again.planned))
    assert (result.status, result.blocked, result.deleted_remote) == ("ok", False, 11)


def test_dry_run_lists_all_actions(env, remote):
    env.write("hoch.txt", "x")
    remote.drop(f"{C}/sub")
    result = env.run(dry_run=True)
    assert result.planned == [("hochladen", "hoch.txt"), ("auf dem NAS löschen", "sub/b.txt")]


def test_cancelled_sync_continues_next_time(env, remote):
    env.write("eins/a", "1")
    env.write("zwei/b", "2")

    def stop(progress):
        if progress.done == 1:
            raise engine.Cancelled

    result = env.run(on_progress=stop)
    assert (result.status, result.message, result.uploaded) == ("stopped", "Angehalten.", 1)
    assert env.run().uploaded == 1
    env.settled()


# --- Filen: Kennung statt Prüfsumme, kein Unterschied zwischen Groß- und Kleinschreibung

F = "/S"


class FilenEnv(Env):
    def __init__(self, tmp_path, remote):
        super().__init__(tmp_path, remote)
        self.cfg = Config(sync=[SyncPair("s", str(self.nas), F, require_mount=False, cloud="filen")])

    def run(self, **kwargs):
        with FilenClient() as client:
            return run_sync(self.cfg, self.db, client, logging.getLogger("test"), **({"now": NOW} | kwargs))

    def cloud(self):
        return {p[len(F) + 1:]: v[-1] for p, v in self.remote.files.items() if p.startswith(F + "/")}

    def cloud_folders(self):
        return {p[len(F) + 1:] for p in self.remote.folders if p.startswith(F + "/")}

    def state(self):
        return self.db.sync_entries(syncer.pair_key(self.cfg.sync[0]))


@pytest.fixture
def filen(tmp_path, filen_cloud, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    env = FilenEnv(tmp_path, filen_cloud)
    env.write("a.txt", "A")
    env.write("leer.txt", "")
    env.write("sub/b.txt", "B")
    filen_cloud.put(f"{F}/sub/c.txt", "C", OLD)
    result = env.run()
    assert counts(result) == (3, 1, 0, 0, 0, 0), result.message
    return env


def test_filen_second_run_does_nothing(filen):
    filen.settled({"a.txt": "A", "leer.txt": "", "sub/b.txt": "B", "sub/c.txt": "C"})


def test_filen_changes_and_deletions_travel_both_ways(filen, filen_cloud):
    filen.write("a.txt", "A2", NEW)
    filen_cloud.put(f"{F}/sub/b.txt", "B2", NEW)
    filen_cloud.drop(f"{F}/sub/c.txt")
    (filen.nas / "leer.txt").unlink()
    assert counts(filen.run()) == (1, 1, 1, 1, 0, 0)
    assert f"{F}/leer.txt" in filen_cloud.trashed
    filen.settled({"a.txt": "A2", "sub/b.txt": "B2"})


def test_filen_conflict_keeps_both(filen, filen_cloud):
    filen.write("a.txt", "NAS", NEW)
    filen_cloud.put(f"{F}/a.txt", "CLOUD", OLD + 5)
    filen.write("sub/b.txt", "NAS", OLD + 5)
    filen_cloud.put(f"{F}/sub/b.txt", "CLOUD", NEW)
    assert filen.run().conflicts == 2
    filen.settled()
    found = filen.local()
    assert (found["a.txt"], found["a (Konflikt 2026-12-23).txt"]) == ("NAS", "CLOUD")
    assert (found["sub/b.txt"], found["sub/b (Konflikt 2026-12-23).txt"]) == ("CLOUD", "NAS")


def test_foreign_change_after_upload_is_noticed(filen, filen_cloud, monkeypatch):
    """Ein anderes Gerät lädt gleich nach uns eine eigene Fassung hoch, noch bevor wir die Kennung abfragen."""
    original = FilenClient.upload

    def upload(self, local, folder):
        original(self, local, folder)
        filen_cloud.put(f"{F}/a.txt", "FREMD", NEW + 5)

    monkeypatch.setattr(FilenClient, "upload", upload)
    filen.write("a.txt", "EIGEN", NEW)
    assert filen.run().uploaded == 1
    monkeypatch.setattr(FilenClient, "upload", original)
    assert filen.run().downloaded == 1
    filen.settled({"a.txt": "FREMD", "leer.txt": "", "sub/b.txt": "B", "sub/c.txt": "C"})


@pytest.mark.parametrize("names", [["a.txt"], ["a.txt", "neu.txt"]])
def test_unconfirmed_upload_is_not_remembered(filen, monkeypatch, names):
    before = filen.state()

    def unsure(self, path, size, sha1):
        raise CloudError("nicht bestätigt")

    original = FilenClient.uploaded_mark
    monkeypatch.setattr(FilenClient, "uploaded_mark", unsure)
    for name in names:
        filen.write(name, "NEU", NEW)
    result = filen.run()
    assert (result.uploaded, result.failed) == (0, len(names)) and filen.state() == before
    monkeypatch.setattr(FilenClient, "uploaded_mark", original)
    assert filen.run().conflicts == 0  # beide Seiten sind gleich, das zeigt der Vergleich
    filen.settled()


def test_filen_first_merge_compares_by_download(tmp_path, filen_cloud):
    env = FilenEnv(tmp_path, filen_cloud)
    for name, here, there in (("gleich", "X", "X"), ("anders", "X", "Y"), ("länger", "X", "YY"), ("leer", "", "")):
        env.write(name, here)
        filen_cloud.put(f"{F}/{name}", there, OLD + 5)
    result = env.run()
    assert counts(result) == (0, 0, 0, 0, 2, 0)
    env.settled()


def test_comparing_by_download_can_be_stopped(tmp_path, filen_cloud, monkeypatch):
    env, cancel, loaded = FilenEnv(tmp_path, filen_cloud), threading.Event(), []
    for i in range(5):
        env.write(f"f{i}", "gleich")
        filen_cloud.put(f"{F}/f{i}", "gleich", OLD + 5)
    original = FilenClient.download_many
    monkeypatch.setattr(FilenClient, "download_many",
                        lambda self, paths, folder: loaded.append(paths) or cancel.set() or original(self, paths, folder))
    with FilenClient(cancel) as client:
        result = run_sync(env.cfg, env.db, client, logging.getLogger("test"), now=NOW)
    assert result.status == "stopped" and len(loaded) == 1


def test_filen_unreadable_name_blocks_deletion(filen, filen_cloud):
    filen_cloud.patch(undecryptable=[f"{F}/sub/b.txt"])
    assert counts(filen.run()) == (0, 0, 0, 0, 0, 0)
    assert "sub/b.txt" in filen.local()


@pytest.mark.parametrize("here, there", [("X.txt", "x.txt"), ("Neu/x.txt", "neu/y.txt")])
def test_case_twins_across_sides_are_left_alone(filen, filen_cloud, caplog, here, there):
    filen.write(here, "NAS")
    filen_cloud.put(f"{F}/{there}", "CLOUD", OLD)
    before = filen.both()
    assert counts(filen.run()) == (0, 0, 0, 0, 0, 0) and filen.both() == before
    assert caplog.text.count("Groß- und Kleinschreibung") == 1


def test_case_twins_on_the_nas_do_not_overwrite_each_other(filen):
    filen.write("A.txt", "Zwilling")
    filen.write("a.txt", "geändert", NEW)
    before = filen.both()
    assert counts(filen.run()) == (0, 0, 0, 0, 0, 0) and filen.both() == before


def test_case_rename_on_nas_deletes_nothing(filen, filen_cloud):
    os.rename(filen.nas / "a.txt", filen.nas / "A.txt")
    os.rename(filen.nas / "sub", filen.nas / "Sub")
    before = filen.both()
    assert counts(filen.run()) == (0, 0, 0, 0, 0, 0) and filen.both() == before
    filen_cloud.drop(f"{F}/a.txt")  # auf der anderen Seite genauso umbenannt
    filen_cloud.put(f"{F}/A.txt", "A", OLD)
    filen_cloud.drop(f"{F}/sub")
    filen_cloud.put(f"{F}/Sub/b.txt", "B", OLD)
    filen_cloud.put(f"{F}/Sub/c.txt", "C", OLD)
    assert counts(filen.run()) == (0, 0, 0, 0, 0, 0)
    filen.settled({"A.txt": "A", "leer.txt": "", "Sub/b.txt": "B", "Sub/c.txt": "C"})


def test_case_twins_do_not_matter_for_proton(fresh):
    fresh.write("a.txt", "1")
    fresh.write("A.txt", "2")
    assert fresh.run().uploaded == 2
    fresh.settled()
