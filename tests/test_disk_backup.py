"""Ganze Backup-Läufe auf eine Platte."""
import errno
import itertools
import logging
import os
import random
import shutil
from datetime import datetime, timedelta

import pytest

from backup_hub import browse, config, disks, engine
from backup_hub.cloud import Cancelled
from backup_hub.config import Config, Roots, Source, SyncPair
from backup_hub.db import Database
from backup_hub.disks import DiskClient
from backup_hub.engine import run_backup
from tests.test_sync_random import NAMES

NOW = datetime(2026, 12, 28, 3)
ID, OTHER = "0123456789abcdef", "fedcba9876543210"


class Env:
    def __init__(self, tmp_path, slot):
        self.slot, self.nas, self.log = slot, tmp_path / "nas", logging.getLogger("test")
        slot()
        self.disk = disks.set_up("platte")
        self.src = Source("Docs", str(self.nas), "docs", require_mount=False, cloud="disk", disk=self.disk.id, disk_name="platte", id="j1")
        self.cfg, self.db = Config(sources=[self.src]), Database(tmp_path / "i.sqlite")
        self.write("a.txt", "eins"), self.write("tief/b.txt", "zwei")

    def write(self, name, text, mtime=1_700_000_000):
        path = self.nas / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (mtime, mtime))

    def client(self):
        return DiskClient(self.src.disk, "platte")

    def run(self, day=0, **kwargs):
        with self.client() as client:
            return run_backup(self.cfg, self.db, client, self.log, now=NOW + timedelta(days=day), **kwargs)

    @property
    def home(self):
        return self.slot.root / "platte/backup-hub"

    def files(self):
        return {p.relative_to(self.home).as_posix(): p.read_text() for p in self.home.rglob("*") if p.is_file()}


@pytest.fixture
def env(tmp_path, slot, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    return Env(tmp_path, slot)


def counts(r):
    return r.status, r.new, r.changed, r.deleted, r.failed


def test_first_second_and_changed_run(env):
    assert counts(env.run()) == ("ok", 2, 0, 0, 0)
    assert counts(env.run()) == ("ok", 0, 0, 0, 0)
    env.write("a.txt", "neu!", 1_700_000_100)
    (env.nas / "tief/b.txt").unlink()
    assert counts(env.run(1)) == ("ok", 0, 1, 1, 0)
    assert env.files() == {"aktuell/docs/a.txt": "neu!", "alte-versionen/docs/2026-12-29_03-00-00/a.txt": "eins",
                           "geloeschte-versionen/docs/2026-12-29_03-00-00/tief/b.txt": "zwei"}


def test_versions_can_be_fetched_and_restored(env, tmp_path):
    env.run()
    (env.nas / "a.txt").unlink()
    env.run(1)
    with env.client() as client:
        [version] = browse.history(env.cfg, env.src, env.db, client, "a.txt")
        assert version["kind"] == "deleted"
        browse.restore(env.cfg, env.src, env.db, client, "a.txt", version["id"])
        names = {e.name: e.kind for e in browse.list_folder(env.cfg, env.src, env.db, client, "")}
    assert (env.nas / "a.txt").read_text() == "eins" and names == {"a.txt": "file", "tief": "folder"}


def test_missing_disk_stops_at_once_and_touches_nothing(env, monkeypatch):
    env.run()
    env.slot.unplug()
    monkeypatch.setattr(engine, "RECONNECT", (99.0,))  # Warten würde den Test aufhalten
    (env.nas / "a.txt").unlink()
    result = env.run()
    assert result.status == "failed" and result.message == "Die Platte „platte“ ist nicht angeschlossen."
    assert list((env.slot.root / "platte").iterdir()) == [] and "a.txt" in env.db.entries(engine.index_key(env.cfg, env.src))


def test_files_removed_from_the_disk_come_back(env):
    """Der Index allein würde sie weiter für gesichert halten."""
    env.run()
    (env.home / "aktuell/docs/a.txt").unlink()
    (env.home / "aktuell/docs/tief/b.txt").write_text("abgeschnitten?")
    assert env.run(1, dry_run=True).planned == [("kopieren", "a.txt"), ("kopieren", "tief/b.txt")]
    assert env.run(1).status == "ok"
    assert env.files() == {"aktuell/docs/a.txt": "eins", "aktuell/docs/tief/b.txt": "zwei",
                           "alte-versionen/docs/2026-12-29_03-00-00/tief/b.txt": "abgeschnitten?"}
    shutil.rmtree(env.home)
    assert counts(env.run(2)) == ("ok", 2, 0, 0, 0)


def test_lost_index_copies_nothing_twice(env, tmp_path, monkeypatch):
    env.run()
    env.db = Database(tmp_path / "neu.sqlite")
    monkeypatch.setattr(DiskClient, "room", lambda self: 0)  # auch auf einer fast vollen Platte
    assert counts(env.run(1)) == ("ok", 0, 0, 0, 0)
    assert env.files().keys() == {"aktuell/docs/a.txt", "aktuell/docs/tief/b.txt"}


def test_two_disks_have_their_own_index(env):
    env.run()
    env.slot("zweite")
    env.src.disk, first = disks.set_up("zweite").id, env.src.disk
    assert engine.index_key(env.cfg, env.src) == f"disk:{env.src.disk}:/backup-hub/aktuell/docs"
    assert counts(env.run()) == ("ok", 2, 0, 0, 0)
    env.src.disk = first
    assert counts(env.run()) == ("ok", 0, 0, 0, 0)


def test_too_little_room_is_reported_before_anything_changes(env, monkeypatch):
    env.run()
    env.write("a.txt", "geändert", 1_700_000_100), env.write("gross", "x" * 3_000_000)
    (env.nas / "tief/b.txt").unlink()
    before = env.files()
    monkeypatch.setattr(DiskClient, "room", lambda self: 1_000_000)
    result = env.run(1)
    assert result.status == "failed" and "3 MB" in result.message and "1 MB" in result.message
    assert env.files() == before


def test_expired_versions_make_room_first(env, monkeypatch):
    env.src.keep_days = 5
    env.run()
    env.write("a.txt", "zweite Fassung", 1_700_000_100)
    env.run(1)
    env.write("a.txt", "dritte", 1_700_000_200)
    monkeypatch.setattr(DiskClient, "room", lambda self: 0 if (self._base() / "backup-hub/alte-versionen/docs/2026-12-29_03-00-00").exists() else 10**9)
    assert env.run(20).status == "ok"
    assert env.files()["aktuell/docs/a.txt"] == "dritte"
    assert [v.archive_path.split("/")[-2] for v in env.db.versions("j1", "a.txt")] == ["2027-01-17_03-00-00"]


@pytest.mark.parametrize("change", [True, False])
def test_expired_deleted_files_go_too(env, change):
    """Auch wenn es auf der Platte noch gar keine geänderten Dateien gibt."""
    env.src.keep_days = 5
    env.run()
    (env.nas / "tief/b.txt").unlink()
    if change:
        env.write("a.txt", "zweite Fassung", 1_700_000_100)
    env.run(1)
    assert len(env.files()) == 2 + change
    env.run(5)
    assert len(env.files()) == 2 + change
    env.run(20)
    assert env.files().keys() == {"aktuell/docs/a.txt"} and env.db.versions_below("j1", "") == []


def test_deleted_files_from_before_stay_reachable_and_expire(env, monkeypatch):
    """Bis 0.9.0 lag Gelöschtes auf der Platte bei den alten Versionen."""
    env.src.keep_days = 5
    env.run()
    (env.nas / "a.txt").unlink()
    with monkeypatch.context() as before:
        before.setattr(Config, "roots", lambda self, cloud: Roots("/backup-hub/aktuell", "/backup-hub/alte-versionen", "/backup-hub/alte-versionen"))
        env.run(1)
    assert "alte-versionen/docs/2026-12-29_03-00-00/a.txt" in env.files()
    env.run(2)
    with env.client() as client:
        [version] = browse.history(env.cfg, env.src, env.db, client, "a.txt")
        browse.restore(env.cfg, env.src, env.db, client, "a.txt", version["id"])
    assert (env.nas / "a.txt").read_text() == "eins"
    env.run(20)
    assert env.files().keys() == {"aktuell/docs/a.txt", "aktuell/docs/tief/b.txt"}


def test_disk_pulled_during_the_run_ends_it(env, monkeypatch):
    env.write("c/c.txt", "drei"), env.write("d/d.txt", "vier")

    def pull(progress):
        if progress.done == 1:
            env.slot.unplug()
            monkeypatch.setattr(disks, "_device", lambda path: -1)

    result = env.run(on_progress=pull)
    assert result.status == "failed" and "getrennt" in result.message and result.failed == 1
    assert list((env.slot.root / "platte").iterdir()) == []
    monkeypatch.undo(), monkeypatch.setenv("BACKUP_HUB_DISK_ROOT", str(env.slot.root))
    monkeypatch.setattr(disks, "is_mount", lambda path: True)
    shutil.rmtree(env.slot.root / "platte")
    (env.slot.root.parent / "abgezogen/platte").rename(env.slot.root / "platte")
    assert env.run(1).status == "ok" and len(env.files()) == 4


def test_ending_message_and_words_fit_a_disk(env, caplog):
    caplog.set_level(logging.INFO)
    env.src.keep_days = 1
    assert "ausgehängt" in env.run().message
    env.write("a.txt", "x", 1_700_000_100)
    env.run(1), env.run(9)
    assert "Cloud" not in caplog.text and "Papierkorb" not in caplog.text and "endgültig gelöscht" in caplog.text


# --- Konfiguration

def disk_source(**values):
    return Source(**({"name": "a", "local_path": "/x", "remote_path": "a", "cloud": "disk", "disk": ID, "disk_name": "usb"} | values))


def test_config_roundtrip():
    cfg = Config(sources=[disk_source(schedule="connect")])
    config.save(cfg)
    assert config.load().sources == cfg.sources and cfg.roots("disk").backups == "/backup-hub/aktuell"


@pytest.mark.parametrize("cfg, text", [
    (Config(sources=[disk_source(disk="")]), "Platte"), (Config(sources=[disk_source(disk="../x")]), "Platte"),
    (Config(sources=[Source("a", "/x", "a", disk=ID)]), "Platte"),
    (Config(sources=[Source("a", "/x", "a", schedule="connect")]), "Anschließen"),
    (Config(sync=[SyncPair("s", "/s", "/S", cloud="disk")]), "Sync"),
    (Config(sources=[disk_source(), disk_source(name="b", remote_path="A")]), "überschneiden"),
])
def test_bad_disk_jobs_are_rejected(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)


def test_same_folder_on_two_disks_is_fine():
    config.validate(Config(sources=[disk_source(), disk_source(name="b", disk=OTHER), Source("c", "/x", "a")]))


# --- Zufall

@pytest.mark.parametrize("seed", range(150))
def test_every_saved_version_stays_reachable(env, monkeypatch, seed):
    """Fehler beim Sichern und Umbenennen, Abbrüche, volle Platte, von Hand gelöschte Kopien: Keine gesicherte Fassung geht verloren."""
    rng, serial = random.Random(seed), itertools.count()
    env.log = logging.getLogger("random")
    env.log.setLevel(logging.CRITICAL)
    env.src.keep_days, failing = 0, [0.0]
    fsync, rename = os.fsync, os.rename

    def maybe(real, codes):
        def call(*args):
            if rng.random() < failing[0]:
                raise OSError(rng.choice(codes), "zufällig")
            return real(*args)
        return call

    monkeypatch.setattr(os, "fsync", maybe(fsync, [errno.EIO, errno.EACCES, errno.ENOSPC]))
    monkeypatch.setattr(os, "rename", maybe(rename, [errno.EIO, errno.EACCES, errno.EINVAL]))
    saved = {}
    mirror = lambda: {p.relative_to(env.home / "aktuell/docs").as_posix(): p.read_text() for p in (env.home / "aktuell/docs").rglob("*") if p.is_file()}
    for round_ in range(8):
        for _ in range(rng.randrange(5)):
            name = rng.choice(NAMES)
            if rng.random() < 0.7:
                env.write(name, rng.choice(["gleich", "", f"inhalt {next(serial)}"]), 1.7e9 + rng.randrange(10**6))
            else:
                (env.nas / name).unlink(missing_ok=True)
        if rng.random() < 0.2 and (there := mirror()):  # jemand räumt die Platte am PC auf
            name = rng.choice(sorted(there))
            (env.home / "aktuell/docs" / name).unlink()
            saved[name].discard(there[name])
        last = round_ == 7
        failing[0] = 0.0 if last else rng.choice([0.0, 0.05, 0.3])
        stop_after, steps = rng.randrange(1, 6) if not last and rng.random() < 0.3 else None, itertools.count(1)

        def progress(p):
            if stop_after and next(steps) > stop_after:
                raise Cancelled

        result = env.run(round_, on_progress=progress)
        assert result.status != "ok" or result.failed == 0
        now, versions = mirror(), env.db.versions_below("j1", "")
        for name, text in now.items():
            saved.setdefault(name, set()).add(text)
        place = lambda v: env.slot.root / "platte" / v.archive_path.lstrip("/")
        assert all(place(v).is_file() for v in versions)
        assert all(v.archive_path.split("/")[2] == {"changed": "alte-versionen", "deleted": "geloeschte-versionen"}[v.kind] for v in versions)
        reachable = {(v.relpath, place(v).read_text()) for v in versions} | set(now.items())
        lost = {(n, t) for n, texts in saved.items() for t in texts} - reachable
        assert not lost, f"Runde {round_}"
    # Was nie bestätigt wurde und auf dem NAS schon wieder weg ist, darf auf der Platte übrig bleiben.
    assert {p.relative_to(env.nas).as_posix(): p.read_text() for p in env.nas.rglob("*") if p.is_file()}.items() <= mirror().items()
    assert not list((env.home / ".unfertig").glob("*"))
