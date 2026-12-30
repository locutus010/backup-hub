"""Mehrere NAS-Ordner in einem Backup-Job."""
import logging
import shutil
from contextlib import closing
from datetime import datetime

import pytest

from backup_hub import browse, config, disks, engine, service
from backup_hub.config import Config, Folder, Source
from backup_hub.db import Database
from backup_hub.engine import run_backup
from backup_hub.folders import arrange
from backup_hub.providers import client_for
from backup_hub.service import Busy, Service

ROOT = "/my-files/backup/nas/b"


# --- Namen

def names(wanted, old=(), left=(), taken=()):
    return [f.name for f in arrange(wanted, [*old], [*left], {*taken})]


def test_one_folder_lies_directly_in_the_job():
    assert arrange([("/nas/a/", None)], [], [], set()) == [Folder("/nas/a", "")]


def test_several_folders_get_their_own_names():
    assert names([("/nas/Doku", None), ("/nas/x/Fotos", None), ("/nas/y/fotos", None), ("/nas/z/Fotos", None)]) \
        == ["Doku", "Fotos", "fotos (2)", "Fotos (3)"]


def test_first_folder_keeps_its_place_when_others_join():
    old = [Folder("/nas/a", "")]
    assert names([("/nas/a", ""), ("/nas/b", None)], old) == ["", "b"]
    assert names([("/nas/b", None), ("/nas/a", "")], old) == ["b", ""]


def test_moved_single_folder_keeps_its_place():
    assert names([("/nas/neu", "")], [Folder("/nas/alt", "")]) == [""]


def test_replaced_folder_starts_in_a_new_place():
    old = [Folder("/nas/a", "a"), Folder("/nas/b", "b")]
    assert names([("/nas/a", "a"), ("/nas/c", "b")], old) == ["a", "c"]
    assert names([("/nas/c", None)], [Folder("/nas/a", "")]) == ["c"]  # Zeile entfernt, andere ergänzt


def test_returning_folder_gets_its_old_place_and_others_avoid_it():
    left = [Folder("/nas/x/Fotos", "Fotos"), Folder("", "Reste")]
    old = [Folder("/nas/a", "")]
    assert names([("/nas/a", ""), ("/nas/x/Fotos", None)], old, left) == ["", "Fotos"]
    assert names([("/nas/a", ""), ("/nas/y/Fotos", None), ("/nas/Reste", None)], old, left) == ["", "Fotos (2)", "Reste (2)"]


def test_names_avoid_what_is_already_there():
    assert names([("/nas/a", ""), ("/nas/Bilder", None)], [Folder("/nas/a", "")], taken={"bilder"}) == ["", "Bilder (2)"]


def test_unknown_names_from_outside_do_not_count():
    assert names([("/nas/a", "erfunden"), ("/nas/b", "")]) == ["a", "b"]


# --- Läufe

class Env:
    def __init__(self, tmp_path, remote):
        self.nas, self.remote, self.clock = tmp_path / "nas", remote, datetime(2026, 12, 1, 3)
        self.nas.mkdir()
        self.write("a/1.txt", "eins"), self.write("b/tief/2.txt", "zwei"), self.write("c/3.txt", "drei")
        config.save(Config(sources=[self.source("a")]))
        self.service = Service(tick_seconds=3600)

    def source(self, *folders, **values):
        first, *more = [f if isinstance(f, Folder) else Folder(str(self.nas / f), "") for f in folders]
        return Source("B", first.path, "b", require_mount=False, id="j1", folder=first.name, more=more, **values)

    @property
    def job(self):
        return config.load().sources[0]

    def folders(self, *paths):
        """Speichert wie das Formular: bekannte Ordner mit Namen, neue ohne."""
        known = {f.path: f.name for f in self.job.folders}
        rows = [(str(self.nas / p), known.get(str(self.nas / p))) for p in paths]
        first, *more = self.service.arrange(rows, self.job)
        self.service.update_job(config.replace(self.job, local_path=first.path, folder=first.name, more=more))

    def write(self, name, text):
        path = self.nas / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run(self, **options):
        cfg = config.load()
        with closing(service.open_db()) as db, client_for(self.job) as client:
            return run_backup(cfg, db, client, logging.getLogger("test"), now=self.clock, **options)

    def cloud(self):
        return {p.removeprefix(ROOT + "/"): v[-1] for p, v in self.remote.files.items() if p.startswith(ROOT + "/")}

    def archived(self):
        return {p for p in self.remote.files if "-versionen/" in p}

    def browse(self, action, *args):
        with closing(service.open_db()) as db, client_for(self.job) as client:
            return action(config.load(), self.job, db, client, *args)


@pytest.fixture
def env(tmp_path, remote):
    return Env(tmp_path, remote)


def test_added_folders_get_subfolders_and_the_first_stays(env):
    env.run()
    before = dict(env.remote.files)
    env.folders("a", "b", "c")
    result = env.run()
    assert (result.status, result.new, result.deleted) == ("ok", 2, 0)
    assert env.cloud() == {"1.txt": "eins", "b/tief/2.txt": "zwei", "c/3.txt": "drei"}
    assert before.items() <= env.remote.files.items()
    result = env.run()
    assert (result.new, result.changed, result.deleted) == (0, 0, 0)


def test_changes_and_deletions_in_every_folder(env):
    env.folders("a", "b", "c")
    env.run()
    env.write("b/tief/2.txt", "zwei neu"), (env.nas / "c/3.txt").unlink(), env.write("c/4.txt", "vier"), env.write("a/5.txt", "fünf")
    result = env.run()
    assert (result.new, result.changed, result.deleted, result.failed) == (2, 1, 1, 0)
    assert env.cloud() == {"1.txt": "eins", "5.txt": "fünf", "b/tief/2.txt": "zwei neu", "c/4.txt": "vier"}
    assert [(e.name, e.kind) for e in env.browse(browse.list_folder, "")] == [("b", "folder"), ("c", "folder"), ("1.txt", "file"), ("5.txt", "file")]
    assert [v["kind"] for v in env.browse(browse.history, "b/tief/2.txt")] == ["current", "changed"]
    assert [v["kind"] for v in env.browse(browse.history, "c/3.txt")] == ["deleted"]


def test_removed_folder_stays_in_the_backup(env):
    env.folders("a", "b", "c")
    env.run()
    before = env.cloud()
    env.folders("a", "c")
    result = env.run()
    assert (result.status, result.new, result.deleted, env.cloud(), env.archived()) == ("ok", 0, 0, before, set())
    assert (env.nas / "b/tief/2.txt").exists()


def test_removed_first_folder_stays_in_the_backup(env):
    env.write("a/c/verwechselbar.txt", "x")
    env.run()
    env.folders("a", "b", "c")
    assert [f.name for f in env.job.folders] == ["", "b", "c (2)"]
    env.run()
    before = env.cloud()
    env.folders("b", "c")
    result = env.run()
    assert (result.status, result.deleted, env.cloud(), env.archived()) == ("ok", 0, before, set())
    env.write("neu/c/y.txt", "y")
    env.folders("b", "c", "neu/c")
    assert [f.name for f in env.job.folders] == ["b", "c (2)", "c (3)"]


def test_returning_folder_is_compared_with_the_cloud(env):
    env.write("b/bleibt.txt", "gleich")
    env.folders("a", "b")
    env.run()
    env.folders("a")
    env.remote.drop(f"{ROOT}/b/tief")  # der Nutzer hat dort aufgeräumt
    env.write("b/bleibt2.txt", "neu")
    env.folders("a", "b")
    assert [f.name for f in env.job.folders] == ["", "b"]
    result = env.run()
    assert (result.new, result.changed, result.deleted) == (2, 0, 0)
    assert env.cloud() == {"1.txt": "eins", "b/tief/2.txt": "zwei", "b/bleibt.txt": "gleich", "b/bleibt2.txt": "neu"}


def test_returning_first_folder_notices_deletions_again(env):
    env.write("a/tief/9.txt", "neun")
    env.folders("a", "b")
    env.run()
    env.folders("b"), env.run(), env.folders("b", "a")
    assert [f.name for f in env.job.folders] == ["b", ""]
    assert (env.run().new, env.cloud()["tief/9.txt"]) == (0, "neun")
    (env.nas / "a/tief/9.txt").unlink()
    assert env.run().deleted == 1 and "tief/9.txt" not in env.cloud()


@pytest.mark.parametrize("damage, text", [("weg", "Quelle fehlt"), ("leer", "Quelle ist leer"), ("gesperrt", "nicht lesbar"), ("ausgehängt", "Mount fehlt")])
def test_one_broken_folder_stops_everything(env, monkeypatch, damage, text):
    env.folders("a", "b", "c")
    env.run()
    before = env.remote.files
    env.write("a/neu.txt", "neu"), (env.nas / "a/1.txt").unlink()
    broken = env.nas / "b"
    if damage in ("weg", "leer"):
        shutil.rmtree(broken)
    if damage == "leer":
        broken.mkdir()
    if damage == "gesperrt":
        broken.chmod(0)
    if damage == "ausgehängt":
        cfg = config.load()
        cfg.sources[0].require_mount = True
        config.save(cfg)
        monkeypatch.setattr(engine, "is_mounted", lambda path: not path.endswith("/b"))
    try:
        result = env.run()
    finally:
        if damage == "gesperrt":
            broken.chmod(0o700)
    assert result.status == "failed" and text in result.message and str(broken) in result.message
    assert env.remote.files == before


def test_later_name_clash_is_reported_and_harms_nothing(env):
    env.folders("a", "b")
    env.run()
    env.write("a/b/tief/2.txt", "aus a"), env.write("a/b/x.txt", "aus a"), env.write("a/gut.txt", "gut")
    result = env.run()
    assert (result.status, result.new, result.failed) == ("ok_with_errors", 1, 2)
    assert env.cloud() == {"1.txt": "eins", "gut.txt": "gut", "b/tief/2.txt": "zwei"}
    planned = env.run(dry_run=True).planned
    assert planned == [("übersprungen", "b/tief/2.txt"), ("übersprungen", "b/x.txt")]


def test_forgotten_index_entries_never_delete(env):
    """Auch wenn jemand die Config von Hand ändert und der Index noch alles kennt."""
    env.folders("a", "b", "c")
    env.run()
    before = env.cloud()
    config.save(Config(sources=[env.source(Folder(str(env.nas / "b"), "b"))]))
    assert (env.run().deleted, env.cloud(), env.archived()) == (0, before, set())


def test_restore_goes_back_to_the_right_folder(env):
    env.folders("a", "b")
    env.run()
    (env.nas / "b/tief/2.txt").unlink(), env.write("b/x", "x"), (env.nas / "a/1.txt").unlink(), env.write("a/x", "x")
    assert env.browse(browse.restore, "b/tief/2.txt", None) == "b/tief/2.txt"
    assert env.browse(browse.restore, "1.txt", None) == "1.txt"
    assert (env.nas / "b/tief/2.txt").read_text() == "zwei" and (env.nas / "a/1.txt").read_text() == "eins"
    assert not (env.nas / "a/b").exists()
    env.folders("a")
    with pytest.raises(ValueError, match="gehört nicht mehr"):
        env.browse(browse.restore, "b/tief/2.txt", None)
    assert not (env.nas / "a/b").exists()


def test_folders_of_a_busy_job_cannot_change(env, monkeypatch):
    monkeypatch.setattr(env.service, "_order", lambda job_id: object())
    with pytest.raises(Busy, match="läuft oder wartet"):
        env.folders("a", "b")
    env.service.update_job(config.replace(env.job, name="Neu"))
    assert env.job.name == "Neu"


def test_deleted_job_forgets_left_folders(env):
    env.folders("a", "b"), env.folders("a")
    with closing(service.open_db()) as db:
        assert db.left_folders("j1") == [Folder(str(env.nas / "b"), "b")]
        env.service.delete_job("j1")
        assert db.left_folders("j1") == []


def test_several_folders_on_a_disk(env, slot):
    slot()
    disk = disks.set_up("platte")
    config.save(Config(sources=[env.source("a", cloud="disk", disk=disk.id, disk_name="platte")]))
    env.run(), env.folders("a", "b", "c")
    assert env.run().new == 2
    there = slot.root / "platte" / "backup-hub" / "aktuell" / "b"
    files = lambda: {p.relative_to(there).as_posix() for p in there.rglob("*") if p.is_file()}
    assert files() == {"1.txt", "b/tief/2.txt", "c/3.txt"}
    env.folders("a", "c")
    assert (env.run().deleted, files()) == (0, {"1.txt", "b/tief/2.txt", "c/3.txt"})
    (there / "b/tief/2.txt").unlink()
    env.folders("a", "b", "c")
    assert (env.run().new, files()) == (1, {"1.txt", "b/tief/2.txt", "c/3.txt"})


# --- Config

def test_config_roundtrip_and_old_format(tmp_path):
    plain, several = Source("p", "/nas/p", "p"), Source("m", "/nas/a", "m", folder="a", more=[Folder("/nas/b", "b")])
    config.save(Config(sources=[plain]))
    assert "folder" not in config.config_path().read_text() and "more" not in config.config_path().read_text()
    config.save(Config(sources=[plain, several]))
    assert config.load().sources == [plain, several]
    assert [f.path for f in several.folders] == ["/nas/a", "/nas/b"]
    assert str(several.on_nas("b/x/y")) == "/nas/b/x/y" and several.folder_of("fremd/x") is None


@pytest.mark.parametrize("source, text", [
    (Source("m", "/nas/a", "m", more=[Folder("/nas/a/tief", "tief")]), "überschneiden"),
    (Source("m", "/nas/a", "m", folder="x", more=[Folder("/nas/b", "X")]), "Unterordner"),
    (Source("m", "/nas/a", "m", more=[Folder("/nas/b", "")]), "Unterordner"),
    (Source("m", "/nas/a", "m", more=[Folder("/nas/b", "x/y")]), "Unterordner"),
    (Source("m", "/nas/a", "m", more=[Folder("/nas/b", "..")]), "Unterordner"),
    (Source("m", "/nas/a", "m", more=[Folder("", "b")]), "unvollständig"),
])
def test_dangerous_folders_are_rejected(source, text):
    with pytest.raises(ValueError, match=text):
        config.validate(Config(sources=[source]))
