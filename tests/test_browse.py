import logging
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from backup_hub import browse, config
from backup_hub.config import Config, Source, SyncPair
from backup_hub.db import Database
from backup_hub.engine import run_backup
from backup_hub.filen import FilenClient
from backup_hub.cloud import CloudError, NotFoundError
from backup_hub.proton import ProtonClient

ROOT, ARCHIVE = "/my-files/backup/nas", "/my-files/backup/alte-versionen"


class World:
    """Ein Backup-Job und ein Sync-Job, beide auf der Fake-Cloud."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "doku"
        self.sync_root = tmp_path / "abgleich"
        self.root.mkdir()
        self.sync_root.mkdir()
        self.src = Source("Doku", str(self.root), "doku", schedule="manual", id="job00001", require_mount=False)
        self.pair = SyncPair("Ab", str(self.sync_root), "/my-files/Ab", schedule="manual", id="job00002",
                             require_mount=False)
        self.cfg = Config(sources=[self.src], sync=[self.pair])
        self.db = Database(config.state_dir() / "index.sqlite")
        self.client = ProtonClient()

    def write(self, relpath, text):
        path = self.root / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def backup(self, day):
        moment = datetime(2026, 12, day, 3, 0)
        result = run_backup(self.cfg, self.db, self.client, logging.getLogger("test"), now=moment)
        assert result.status == "ok", result.message

    def list(self, folder="", job=None):
        return browse.list_folder(self.cfg, job or self.src, self.db, self.client, folder)

    def history(self, relpath, job=None):
        return browse.history(self.cfg, job or self.src, self.db, self.client, relpath)

    def fetch(self, relpath, version, folder, job=None):
        return browse.fetch(self.cfg, job or self.src, self.db, self.client, relpath, version, folder)

    def restore(self, relpath, version, job=None):
        return browse.restore(self.cfg, job or self.src, self.db, self.client, relpath, version)

    def leftovers(self):
        return list(self.root.glob(".backup-hub/*"))


@pytest.fixture
def world(tmp_path, remote):
    return World(tmp_path)


@pytest.fixture
def three(world):
    """a.txt in drei Fassungen, alt/weg.txt gelöscht."""
    world.write("a.txt", "eins")
    world.write("alt/weg.txt", "weg")
    world.write("b/c.txt", "c")
    world.backup(1)
    world.write("a.txt", "zwei!")
    world.backup(2)
    world.write("a.txt", "drei!!")
    (world.root / "alt/weg.txt").unlink()
    (world.root / "alt").rmdir()
    world.backup(3)
    return world


def shown(entries):
    return [(e.name, e.kind, e.deleted, e.versions) for e in entries]


def test_folder_shows_current_and_deleted_files(three, remote):
    remote.drop(f"{ROOT}/doku/alt")  # aufgeräumter Ordner: lebt nur noch in den Versionen
    assert shown(three.list()) == [("alt", "folder", True, 0), ("b", "folder", False, 0), ("a.txt", "file", False, 2)]
    [entry] = three.list("alt")
    assert (entry.name, entry.kind, entry.deleted, entry.versions, entry.size) == ("weg.txt", "file", True, 1, 3)
    assert three.list()[2].size == 6


def test_unknown_folder_and_job_without_backup(world):
    assert world.list() == []
    with pytest.raises(NotFoundError):
        world.list("gibt/es/nicht")


def test_folder_hides_work_folder_and_unusable_names(world, remote):
    remote.put("/my-files/Ab/.backup-hub/x", "x")
    remote.put("/my-files/Ab/ok.txt", "ok")
    remote.patch(raw_nodes={"/my-files/Ab": [
        {"uid": "1", "type": "file", "name": {"ok": False}},
        {"uid": "2", "type": "file", "name": {"ok": True, "value": "a/b"}},
        {"uid": "3", "type": "file", "name": {"ok": True, "value": "Notiz"}, "mediaType": "application/vnd.proton.doc",
         "activeRevision": {"uid": "3#1"}}]})
    assert shown(world.list(job=world.pair)) == [("Notiz", "other", False, 0), ("ok.txt", "file", False, 0)]


def test_conflict_copies_are_marked(world, remote):
    remote.put("/my-files/Ab/Plan (Konflikt 2026-12-01).txt", "x")
    remote.put("/my-files/Ab/Plan (Konflikt 2026-12-01 2).txt", "x")
    remote.put("/my-files/Ab/Plan.txt", "x")
    assert [e.conflict for e in world.list(job=world.pair)] == [True, True, False]


def test_history_current_first(three):
    items = three.history("a.txt")
    assert [(i["kind"], i["size"]) for i in items] == [("current", 6), ("changed", 5), ("changed", 4)]
    assert items[0]["id"] is None and items[1]["id"] > items[2]["id"]
    assert all(datetime.fromisoformat(i["saved_at"]) for i in items)
    assert [i["kind"] for i in three.history("alt/weg.txt")] == ["deleted"]
    with pytest.raises(NotFoundError):
        three.history("nie.txt")


def test_fetch_old_version(three, tmp_path):
    current, second, first = three.history("a.txt")
    for item, text in ((current, "drei!!"), (second, "zwei!"), (first, "eins")):
        folder = tmp_path / f"dl{item['id']}"
        folder.mkdir()
        path = three.fetch("a.txt", item["id"], folder)
        assert path.name == "a.txt" and path.read_text() == text


def test_fetch_checks_content(three, tmp_path, remote, monkeypatch):
    monkeypatch.setattr(browse, "file_sha1", lambda path: "falsch")
    with pytest.raises(CloudError, match="Prüfsumme"):
        three.fetch("a.txt", None, tmp_path)


def test_version_of_other_job_or_file_is_refused(three, tmp_path):
    version = three.history("a.txt")[1]["id"]
    for job, relpath in ((three.pair, "a.txt"), (three.src, "b/c.txt")):
        with pytest.raises(NotFoundError):
            three.fetch(relpath, version, tmp_path, job)
    with pytest.raises(NotFoundError):
        three.fetch("a.txt", 99999, tmp_path)


def test_fetch_needs_free_space(three, tmp_path, monkeypatch):
    monkeypatch.setattr(browse, "RESERVE", 1 << 62)
    with pytest.raises(browse.NoSpace, match="Platz"):
        three.fetch("a.txt", None, tmp_path)
    with pytest.raises(browse.NoSpace):
        three.restore("a.txt", three.history("a.txt")[1]["id"])


def test_restore_never_overwrites(three):
    version = three.history("a.txt")[2]
    stamp = datetime.fromisoformat(version["saved_at"]).astimezone().strftime("%Y-%m-%d %H-%M")
    assert three.restore("a.txt", version["id"]) == f"a (Stand {stamp}).txt"
    assert three.restore("a.txt", version["id"]) == f"a (Stand {stamp}, 2).txt"
    assert (three.root / f"a (Stand {stamp}).txt").read_text() == "eins"
    assert (three.root / "a.txt").read_text() == "drei!!"
    assert three.leftovers() == []


def test_restore_into_deleted_folder(three):
    """Ist der ursprüngliche Platz frei, kommt die Datei genau dorthin zurück."""
    assert three.restore("alt/weg.txt", three.history("alt/weg.txt")[0]["id"]) == "alt/weg.txt"
    path = three.root / "alt/weg.txt"
    assert path.read_text() == "weg"
    three.backup(4)
    assert [i["kind"] for i in three.history("alt/weg.txt")] == ["current", "deleted"]


def test_restore_keeps_modification_time(world, remote):
    remote.put("/my-files/Ab/x.txt", "x", mtime=1700000000.0)
    assert world.restore("x.txt", None, world.pair) == "x.txt"
    assert (world.sync_root / "x.txt").stat().st_mtime == 1700000000.0


def test_restore_to_readonly_folder_is_explained(three):
    version = three.history("a.txt")[1]["id"]
    three.root.chmod(0o555)
    try:
        with pytest.raises(ValueError, match="nur lesbar eingebunden"):
            three.restore("a.txt", version)
    finally:
        three.root.chmod(0o755)


def test_restore_needs_mount(three, monkeypatch):
    three.src.require_mount = True
    monkeypatch.setattr("backup_hub.engine.is_mounted", lambda path: False)
    with pytest.raises(ValueError, match="nicht eingebunden"):
        three.restore("a.txt", None)


def test_symlink_inside_job_cannot_escape(three, tmp_path):
    outside = tmp_path / "draussen"
    outside.mkdir()
    (three.root / "alt").symlink_to(outside)
    with pytest.raises(browse.NotAllowed):
        three.restore("alt/weg.txt", three.history("alt/weg.txt")[0]["id"])
    (three.root / "alt").unlink()
    assert not (three.root / ".backup-hub").exists()  # abgelehnt, bevor etwas angelegt wurde
    (three.root / ".backup-hub").symlink_to(outside)
    with pytest.raises(browse.NotAllowed):
        three.restore("alt/weg.txt", three.history("alt/weg.txt")[0]["id"])
    assert list(outside.iterdir()) == []


def test_old_restore_leftovers_are_removed(three):
    stale, fresh = (three.root / f".backup-hub/restore-{n}" for n in ("alt", "neu"))
    for folder in (stale, fresh):
        folder.mkdir(parents=True)
    os.utime(stale, (time.time() - 3 * 86400,) * 2)
    three.restore("a.txt", None)
    assert three.leftovers() == [fresh]


def trash(world, stamp, relpath, text):
    path = world.sync_root / ".backup-hub/papierkorb" / stamp / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_put_back_from_trash(world):
    trash(world, "2026-12-01_03-00-00", "tief/x.txt", "alt")
    newer = trash(world, "2026-12-02_03-00-00", "tief/x.txt", "neuer")
    trash(world, "kein-stempel", "y.txt", "y")
    assert browse.nas_trash(world.pair) == [
        {"stamp": "2026-12-02_03-00-00", "relpath": "tief/x.txt", "size": 5},
        {"stamp": "2026-12-01_03-00-00", "relpath": "tief/x.txt", "size": 3}]
    assert browse.put_back(world.pair, "2026-12-02_03-00-00", "tief/x.txt") == "tief/x.txt"
    assert (world.sync_root / "tief/x.txt").read_text() == "neuer" and not newer.exists()
    assert browse.put_back(world.pair, "2026-12-01_03-00-00", "tief/x.txt") == "tief/x (Stand 2026-12-01 03-00).txt"
    assert browse.nas_trash(world.pair) == []


def test_put_back_refuses_foreign_places(world, tmp_path):
    (tmp_path / "geheim").write_text("g")
    folder = trash(world, "2026-12-01_03-00-00", "x.txt", "x").parent
    (folder / "link").symlink_to(tmp_path / "geheim")
    (folder / "ordner").symlink_to(tmp_path)
    for stamp, relpath in (("..", "x.txt"), ("2026-12-01_03-00-00", "../x"), ("2026-12-01_03-00-00", "link"),
                           ("2026-12-01_03-00-00", "ordner/geheim"), ("2026-12-09_03-00-00", "x.txt")):
        with pytest.raises((browse.NotAllowed, NotFoundError)):
            browse.put_back(world.pair, stamp, relpath)
    assert [i["relpath"] for i in browse.nas_trash(world.pair)] == ["x.txt"]


@pytest.mark.parametrize("path", ["", ".", "..", "/etc/passwd", "a/../b", "a//b", "a/", "./a", "a\0b", ".backup-hub/x",
                                  "a/.backup-hub"])
def test_unsafe_paths(path, world, tmp_path):
    with pytest.raises(browse.NotAllowed):
        browse.safe_relpath(path)
    for call in (world.history, lambda p: world.fetch(p, None, tmp_path), lambda p: world.restore(p, None)):
        with pytest.raises(browse.NotAllowed):
            call(path)


def test_strange_but_fine_paths():
    for path in ("a b/ü.txt", "...", "a\\b", '"<x>"', "-rf"):
        assert browse.safe_relpath(path) == path


def test_download_retries_busy_cli(three, tmp_path, remote, monkeypatch):
    monkeypatch.setattr("backup_hub.proton.BUSY_SLEEP", 0)
    remote.patch(busy={"download": 2})
    assert three.fetch("a.txt", None, tmp_path).read_text() == "drei!!"


def test_versions_of_a_filen_job(tmp_path, filen_cloud):
    world = World(tmp_path)
    world.src.cloud, world.client = "filen", FilenClient()
    with world.client:
        world.write("Tief/a.txt", "eins")
        world.write("Tief/leer.txt", "")
        world.backup(1)
        world.write("Tief/a.txt", "zwei!")
        world.backup(2)
        (world.root / "Tief/leer.txt").unlink()
        world.backup(3)
        assert [(e.name, e.versions, e.deleted) for e in world.list("Tief")] == [("a.txt", 1, False), ("leer.txt", 1, True)]
        current, old = world.history("Tief/a.txt")
        assert (current["kind"], current["size"], old["size"]) == ("current", 5, 4)
        for version, text in ((None, "zwei!"), (old["id"], "eins")):
            folder = tmp_path / f"laden-{version}"
            folder.mkdir()
            assert world.fetch("Tief/a.txt", version, folder).read_text() == text
        [gone] = world.history("Tief/leer.txt")
        assert world.restore("Tief/leer.txt", gone["id"]) == "Tief/leer.txt"
        assert (world.root / "Tief/leer.txt").read_bytes() == b""
