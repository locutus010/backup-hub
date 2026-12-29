"""Fotos aus der Zeitleiste aufs NAS, immer nur in diese Richtung."""
import errno
import json
import logging
import os
import time
from collections import namedtuple
from pathlib import Path

import pytest

from backup_hub import engine, photos
from backup_hub.cloud import AuthError, Cancelled, CloudError
from backup_hub.config import PhotoJob
from backup_hub.db import Database
from backup_hub.diff import WORK_DIR
from backup_hub.photos import run_photos
from backup_hub.proton import READING, ProtonPhotos

DEC = "2026/2026-12"


class Env:
    def __init__(self, tmp_path, remote):
        self.nas, self.remote, self.log = tmp_path / "nas", remote, logging.getLogger("test")
        self.nas.mkdir()
        self.db = Database(tmp_path / "i.sqlite")
        self.job = PhotoJob("Handy", str(self.nas), require_mount=False, id="f1")
        remote.patch(calls=[])

    def run(self, **options):
        with ProtonPhotos() as library:
            return run_photos(self.job, self.db, library, self.log, **options)

    def files(self) -> dict[str, str]:
        return {p.relative_to(self.nas).as_posix(): p.read_text() for p in self.nas.rglob("*") if p.is_file()}

    def write(self, name, text):
        path = self.nas / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def loads(self):
        """So viele Downloads gab es seit der letzten Frage."""
        count = self.remote.calls.count(["photo", "download"])
        self.remote.patch(calls=[])
        return count


@pytest.fixture
def env(tmp_path, remote, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0)
    yield Env(tmp_path, remote)
    monkeypatch.undo()
    time.tzset()


def test_photos_are_sorted_by_month_and_loaded_once(env):
    env.remote.photo("u1", "IMG_1.HEIC", "eins", "2026-12-05T12:00:00.000Z")
    env.remote.photo("u2", "IMG_2.JPG", "zwei", "2010-02-01T08:00:00.000Z")
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok", 2, 0)
    assert env.files() == {f"{DEC}/IMG_1.HEIC": "eins", "2010/2010-02/IMG_2.JPG": "zwei"}
    assert (env.nas / DEC / "IMG_1.HEIC").stat().st_mtime == 1796472000
    assert not (env.nas / WORK_DIR).exists()
    assert env.loads() == 1  # beide in einem Aufruf
    result = env.run()
    assert (result.status, result.new, env.loads()) == ("ok", 0, 0)


def test_month_follows_local_time(env):
    env.remote.photo("u1", "a.jpg", "x", "2026-11-30T23:30:00.000Z")
    env.run()
    assert [*env.files()] == [f"{DEC}/a.jpg"]


def test_photos_with_the_same_name_all_arrive(env):
    for n in range(4):
        env.remote.photo(f"u{n}", "IMG_1.JPG", f"inhalt {n}", f"2026-12-0{n + 1}T12:00:00.000Z")
    env.remote.photo("u9", "img_1.jpg", "klein geschrieben", "2026-12-09T12:00:00.000Z")
    result = env.run()
    assert (result.new, result.failed) == (5, 0)
    assert env.files() == {f"{DEC}/IMG_1.JPG": "inhalt 0", f"{DEC}/IMG_1 (2).JPG": "inhalt 1", f"{DEC}/IMG_1 (3).JPG": "inhalt 2",
                           f"{DEC}/IMG_1 (4).JPG": "inhalt 3", f"{DEC}/img_1 (5).jpg": "klein geschrieben"}


def test_video_of_a_live_photo_lies_next_to_it(env):
    env.write(f"{DEC}/IMG_1.HEIC", "fremd")
    env.remote.photo("v1", "IMG_1.MOV", "film", hidden=True)
    env.remote.photo("u1", "IMG_1.HEIC", "bild", related=["v1"])
    assert env.run().new == 2
    assert env.files() == {f"{DEC}/IMG_1.HEIC": "fremd", f"{DEC}/IMG_1 (2).HEIC": "bild", f"{DEC}/IMG_1 (2).MOV": "film"}
    env.loads()
    assert (env.run().new, env.remote.calls.count(["filesystem", "info"])) == (0, 0)
    (env.nas / DEC / "IMG_1 (2).MOV").unlink()
    assert env.run().new == 1
    assert env.files()[f"{DEC}/IMG_1 (2).MOV"] == "film"


def test_missing_video_does_not_stop_the_picture(env):
    env.remote.photo("u1", "IMG_1.HEIC", "bild", related=["weg"])
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 1, 1)


def test_nothing_on_the_nas_is_overwritten(env):
    env.write(f"{DEC}/a.jpg", "von mir")
    (env.nas / DEC / "b.jpg").symlink_to("/nirgendwo")
    env.remote.photo("u1", "a.jpg", "aus der Cloud")
    env.remote.photo("u2", "b.jpg", "zwei")
    env.run()
    assert env.files() == {f"{DEC}/a.jpg": "von mir", f"{DEC}/a (2).jpg": "aus der Cloud", f"{DEC}/b (2).jpg": "zwei"}
    assert (env.nas / DEC / "b.jpg").is_symlink()


def test_file_appearing_during_the_download_stays(env, monkeypatch):
    env.remote.photo("u1", "a.jpg", "aus der Cloud")
    fetch = ProtonPhotos.fetch

    def slow(self, *args):
        env.write(f"{DEC}/a.jpg", "gerade angelegt")
        return fetch(self, *args)

    monkeypatch.setattr(ProtonPhotos, "fetch", slow)
    env.run()
    assert env.files() == {f"{DEC}/a.jpg": "gerade angelegt", f"{DEC}/a (2).jpg": "aus der Cloud"}


def test_lost_index_loads_nothing_again(env, tmp_path):
    for n in range(3):
        env.remote.photo(f"u{n}", "a.jpg", f"inhalt {n}")
    env.remote.photo("v", "a.mov", "film", hidden=True)
    env.remote.photo("w", "z.jpg", "live", related=["v"])
    env.run(), env.loads()
    before = env.files()
    env.db = Database(tmp_path / "neu.sqlite")
    result = env.run()
    assert (result.status, result.new, env.loads(), env.files()) == ("ok", 0, 0, before)
    assert len(env.db.photos("f1")) == 5


def test_new_identity_of_the_same_photo_is_recognised(env):
    env.remote.photo("alt", "a.jpg", "bild")
    env.run(), env.loads()
    env.remote.drop_photo("alt")
    env.remote.photo("neu", "a.jpg", "bild")
    assert (env.run().new, env.loads(), env.files()) == (0, 0, {f"{DEC}/a.jpg": "bild"})


def test_photo_deleted_at_proton_stays_on_the_nas(env):
    env.remote.photo("u1", "a.jpg", "bild")
    env.run()
    env.remote.drop_photo("u1")
    result = env.run()
    assert (result.status, result.deleted, env.files()) == ("ok", 0, {f"{DEC}/a.jpg": "bild"})


def test_photo_deleted_on_the_nas_comes_back(env):
    env.remote.photo("u1", "a.jpg", "bild")
    env.run()
    (env.nas / DEC / "a.jpg").unlink()
    assert (env.run().new, env.files()) == (1, {f"{DEC}/a.jpg": "bild"})


def test_photo_edited_on_the_nas_stays_beside_the_original(env):
    env.remote.photo("u1", "a.jpg", "bild")
    env.run()
    env.write(f"{DEC}/a.jpg", "bearbeitet")
    env.run()
    assert env.files() == {f"{DEC}/a.jpg": "bearbeitet", f"{DEC}/a (2).jpg": "bild"}
    assert env.run().new == 0


def test_photo_changed_at_proton_keeps_both(env):
    env.remote.photo("u1", "a.jpg", "bild")
    env.run()
    env.remote.photo("u1", "a.jpg", "neue Fassung")
    env.run()
    assert env.files() == {f"{DEC}/a.jpg": "bild", f"{DEC}/a (2).jpg": "neue Fassung"}
    assert env.run().new == 0


def test_garbled_download_is_tried_again(env):
    env.remote.photo("u1", "a.jpg", "eins", garbled=2)
    env.remote.photo("u2", "b.jpg", "zwei")
    result = env.run()
    assert (result.status, result.new) == ("ok", 2)
    assert env.files() == {f"{DEC}/a.jpg": "eins", f"{DEC}/b.jpg": "zwei"}


def test_photo_that_stays_garbled_never_arrives(env):
    env.remote.photo("u1", "a.jpg", "eins", garbled=99)
    env.remote.photo("u2", "b.jpg", "zwei")
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 1, 1)
    assert env.files() == {f"{DEC}/b.jpg": "zwei"}
    assert [*env.db.photos("f1")] == ["u2"]


def test_photo_without_checksum_is_checked_by_size(env):
    env.remote.photo("u1", "a.jpg", "eins", no_sha1=True)
    env.remote.photo("u2", "b.jpg", "etwas länger", no_sha1=True, garbled=99)
    result = env.run()
    assert (result.new, result.failed, env.files()) == (1, 1, {f"{DEC}/a.jpg": "eins"})
    assert (env.run().new, env.files()) == (0, {f"{DEC}/a.jpg": "eins"})


def test_photo_gone_since_the_listing_is_left_out(env):
    env.remote.photo("u1", "a.jpg", "eins", missing=True)
    env.remote.photo("u2", "b.jpg", "zwei")
    assert (env.run().status, env.files()) == ("ok", {f"{DEC}/b.jpg": "zwei"})


@pytest.mark.parametrize("name, stored", [
    ("a/b:c?.jpg", "a_b_c_.jpg"), ("../../x.jpg", ".._.._x.jpg"), ("Ä ö.jpg", "Ä ö.jpg"),
    ("A\u0308.jpg", "Ä.jpg"), ("ä" * 150 + ".jpg", "ä" * 100 + ".jpg"), ("ohne Endung", "ohne Endung"), ("zeile\n.jpg", "zeile_.jpg")])
def test_strange_names(env, name, stored):
    env.remote.photo("u1", name, "x")
    if len(name) > 150:  # so lang kann auch das Original keine Datei anlegen
        assert photos.local_name(name) == stored
        return
    assert env.run().new == 1
    assert env.files() == {f"{DEC}/{stored}": "x"}


def test_name_made_of_dots():
    assert (photos.local_name(".."), photos.local_name("a. ")) == ("Unbenannt", "a")


def test_unreadable_name_still_saves_the_photo(env):
    env.remote.photo("u1", None, "x")
    assert env.run().new == 1
    name, = env.files()
    assert name.startswith(f"{DEC}/Foto-") and name.endswith(".jpg")


# --- Schutz

def test_only_reading_commands_reach_proton(env):
    env.remote.put("/my-files/a.txt", "bleibt")
    env.remote.photo("v1", "a.mov", "film", hidden=True)
    env.remote.photo("u1", "a.jpg", "bild", related=["v1"])
    env.remote.photo("u2", "b.jpg", "bild 2", garbled=9)
    before = json.loads(env.remote.path.read_text())
    env.run(dry_run=True), env.run()
    (env.nas / DEC / "a.jpg").unlink()
    env.run()
    after = json.loads(env.remote.path.read_text())
    assert {tuple(call) for call in after["calls"]} == READING
    for state in (before, after):
        state.pop("calls"), state["photos"]["u2"].pop("garbled")
    assert after == before


@pytest.mark.parametrize("command", [
    ("photo", "upload"), ("filesystem", "trash"), ("filesystem", "delete"), ("filesystem", "empty-trash"), ("filesystem", "upload"),
    ("filesystem", "move"), ("album", "delete"), ("album", "add-photo"), ("auth", "logout")])
def test_changing_commands_never_start(env, command):
    with pytest.raises(RuntimeError, match="liest nur"):
        ProtonPhotos()._run(*command, "/photos/u1")
    assert env.remote.calls == []


def test_library_offers_no_way_to_change_anything():
    assert not {"upload", "upload_many", "move", "trash", "trash_many", "archive_many", "ensure_folder"} & set(dir(ProtonPhotos))


def failed(env, text):
    result = env.run()
    assert result.status == "failed" and text in result.message, result
    assert env.files() == {} and env.db.photos("f1") == {}


def test_missing_mount_stops_before_anything(env, monkeypatch):
    env.remote.photo("u1", "a.jpg", "x")
    env.job.require_mount = True
    monkeypatch.setattr(engine, "is_mounted", lambda path: False)
    failed(env, "Mount fehlt")


def test_read_only_folder_is_explained(env):
    env.remote.photo("u1", "a.jpg", "x")
    env.nas.chmod(0o500)
    try:
        failed(env, "nur lesbar")
    finally:
        env.nas.chmod(0o700)


def test_expired_login(env):
    env.remote.patch(logged_in=False)
    failed(env, "Anmeldung bei Proton Drive abgelaufen")


def test_unreadable_timeline(env):
    env.remote.photo("u1", "a.jpg", "x")
    env.remote.patch(fail={"timeline": 1})
    failed(env, "Foto-Liste")


def test_too_little_space(env, monkeypatch):
    env.remote.photo("u1", "a.jpg", "x" * 2000)
    monkeypatch.setattr(photos.shutil, "disk_usage", lambda path: namedtuple("Usage", "total used free")(9000, 8000, 1000))
    failed(env, "Gebraucht werden 2 KB, frei ist noch 1 KB")


@pytest.mark.parametrize("code, text", [(errno.ENOSPC, "voll"), (errno.EROFS, "nur lesbar")])
def test_full_or_locked_folder_ends_the_run(env, monkeypatch, code, text):
    for n in range(3):
        env.remote.photo(f"u{n}", f"{n}.jpg", "x")

    def rename(source, target):
        raise OSError(code, "simuliert")

    monkeypatch.setattr(photos.os, "rename", rename)
    result = env.run()
    assert result.status == "failed" and text in result.message
    assert env.files() == {}


def test_folder_unmounted_during_the_run(env, monkeypatch):
    env.remote.photo("u1", "a.jpg", "x")
    devices = iter([1, 2, 2, 2])
    monkeypatch.setattr(photos, "_device", lambda path: next(devices))
    result = env.run()
    assert result.status == "failed" and "ausgehängt" in result.message
    assert env.files() == {} and env.db.photos("f1") == {}


def test_locked_month_only_affects_its_own_photos(env):
    env.remote.photo("u1", "a.jpg", "eins")
    env.remote.photo("u2", "b.jpg", "zwei", "2010-02-01T08:00:00.000Z")
    (env.nas / DEC).mkdir(parents=True)
    (env.nas / DEC).chmod(0)
    try:
        result = env.run()
    finally:
        (env.nas / DEC).chmod(0o700)
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 1, 1)
    assert env.files() == {"2010/2010-02/b.jpg": "zwei"}
    assert env.run().new == 1


def test_locked_month_with_a_live_photo(env):
    env.remote.photo("v1", "a.mov", "film", hidden=True)
    env.remote.photo("u1", "a.jpg", "bild", related=["v1"])
    env.run()
    (env.nas / DEC).chmod(0)
    try:
        result = env.run()
    finally:
        (env.nas / DEC).chmod(0o700)
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 0, 2)
    assert (env.run().new, len(env.files())) == (0, 2)


def test_unreadable_place_never_counts_as_free(env, monkeypatch):
    env.write(f"{DEC}/a.jpg", "von mir")
    env.remote.photo("u1", "a.jpg", "aus der Cloud")
    lstat = Path.lstat

    def broken(self):
        if self.name == "a.jpg":
            raise OSError(errno.EIO, "simuliert")
        return lstat(self)

    monkeypatch.setattr(Path, "lstat", broken)
    result = env.run()
    monkeypatch.undo()
    assert (result.new, result.failed, env.files()) == (0, 1, {f"{DEC}/a.jpg": "von mir"})


def test_folder_gone_after_a_failure_is_explained(env, monkeypatch):
    env.remote.photo("u1", "a.jpg", "x")

    def fetch(self, *args):
        env.nas.rename(env.nas.with_name("weg"))
        raise CloudError("weg")

    monkeypatch.setattr(ProtonPhotos, "fetch", fetch)
    result = env.run()
    assert result.status == "failed" and "Quelle fehlt" in result.message


def test_login_lost_during_the_run(env, monkeypatch):
    for n in range(3):
        env.remote.photo(f"u{n}", f"{n}.jpg", "x")

    def fetch(self, *args):
        env.remote.patch(logged_in=False)
        raise AuthError("need to login")

    monkeypatch.setattr(ProtonPhotos, "fetch", fetch)
    result = env.run()
    assert result.status == "failed" and "abgelaufen" in result.message


def test_stopped_run_continues_later(env, monkeypatch):
    monkeypatch.setattr(engine, "BATCH_FILES", 2)
    for n in range(5):
        env.remote.photo(f"u{n}", f"{n}.jpg", str(n), f"2026-12-0{n + 1}T12:00:00.000Z")

    def stop(progress):
        if progress.done >= 2:
            raise Cancelled

    result = env.run(on_progress=stop)
    assert (result.status, result.new, len(env.files())) == ("stopped", 2, 2)
    assert not (env.nas / WORK_DIR).exists()
    seen = []
    assert env.run(on_progress=seen.append).new == 3
    assert (seen[-1].done, seen[-1].total) == (3, 3)


def test_dry_run_changes_nothing(env):
    env.write(f"{DEC}/schon da.jpg", "gleich")
    env.remote.photo("u0", "schon da.jpg", "gleich")
    env.remote.photo("v1", "a.mov", "film", hidden=True)
    env.remote.photo("u1", "a.jpg", "bild", related=["v1"])
    result = env.run(dry_run=True)
    assert result.status == "ok"
    assert result.planned == [("laden", f"{DEC}/a.jpg"), ("laden", f"{DEC}/a.mov")]
    assert env.files() == {f"{DEC}/schon da.jpg": "gleich"} and env.db.photos("f1") == {}
    assert env.loads() == 0


def test_leftovers_of_a_crashed_run_are_removed(env):
    env.write(f"{WORK_DIR}/tmp/abc/halb.jpg", "halb")
    env.write(f"{WORK_DIR}/papierkorb/x", "gehört nicht mir")
    env.remote.photo("u1", "a.jpg", "x")
    env.run()
    assert env.files() == {f"{DEC}/a.jpg": "x", f"{WORK_DIR}/papierkorb/x": "gehört nicht mir"}


def test_deleting_a_job_forgets_its_photos(env):
    env.remote.photo("u1", "a.jpg", "x")
    env.run()
    env.db.drop_job("f1")
    assert env.db.photos("f1") == {}


def test_broken_group_falls_back_to_single_photos(env, monkeypatch):
    for n in range(3):
        env.remote.photo(f"u{n}", f"{n}.jpg", str(n))
    fetch, sizes = ProtonPhotos.fetch, []

    def flaky(self, group, folder):
        sizes.append(len(group))
        if len(group) > 1:
            raise CloudError("eins davon fehlt")
        return fetch(self, group, folder)

    monkeypatch.setattr(ProtonPhotos, "fetch", flaky)
    assert (env.run().new, sizes) == (3, [3, 1, 1, 1])
