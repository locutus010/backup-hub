"""Zufällige Änderungen, Fehler und Abbrüche: Jede je gesicherte Fassung bleibt erhalten und auffindbar."""
import itertools
import logging
import os
import random
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backup_hub import engine
from backup_hub.cloud import Cancelled, CloudError, NotFoundError
from backup_hub.config import Config, Folder, Source
from backup_hub.db import Database
from backup_hub.engine import cloud_root, run_backup
from tests.test_sync_random import NAMES, FilenMemory, MemoryCloud


class Unconfirmed:
    def upload_many(self, paths, folder):
        """Manchmal kommt die Datei an, aber die Bestätigung nicht."""
        self._maybe_fail()
        failed = super().upload_many(paths, folder)
        self._maybe_fail()
        return failed


class ProtonBackup(Unconfirmed, MemoryCloud):
    def move(self, path, folder):
        self._maybe_fail()
        if path not in self.files or folder not in self.folders:
            raise NotFoundError("Node not found")
        self.files[f"{folder}/{path.rsplit('/', 1)[1]}"] = self.files.pop(path)
        self._maybe_fail()

    def archive_many(self, items, folder):
        self._maybe_fail()
        self.ensure_folder(folder)
        failed = {}
        for uid, path in items.items():
            target = f"{folder}/{path.rsplit('/', 1)[1]}"
            if self.rng.random() < self.failing or target in self.files:
                failed[uid] = "zufälliger Fehler"
            else:
                self.files[target] = self.files[path][-1:]
        return failed


class FilenBackup(Unconfirmed, FilenMemory):
    def move(self, path, folder):
        self._maybe_fail()
        path, target = self.real(path), self.real(f"{folder}/{path.rsplit('/', 1)[1]}")
        if path not in self.files or self.real(folder) not in self.folders:
            raise NotFoundError("nicht gefunden")
        if target in self.files:
            raise CloudError("belegt")
        for part in (self.files, self.uids):
            part[target] = part.pop(path)
        self._maybe_fail()

    def archive_many(self, items, folder):
        self._maybe_fail()
        self.ensure_folder(folder)
        failed = {}
        for uid, path in items.items():
            assert self.uids[self.real(path)] == uid
            failing, self.failing = self.failing, 0.0
            try:
                if self.rng.random() < failing:
                    raise CloudError("zufälliger Fehler")
                self.move(path, folder)
            except CloudError as exc:
                failed[uid] = str(exc)
            self.failing = failing
        return failed


TWINS = ["A.txt", "O/c.txt", "o/P/d.txt"]


# Unterordner im Ziel je NAS-Ordner; "" = direkt im Job-Ordner
LAYOUTS = [[""]] * 150 + [["", "zwei"]] * 60 + [["eins", "zwei", "drei"]] * 60


@pytest.mark.parametrize("seed", range(len(LAYOUTS)))
@pytest.mark.parametrize("kind", [ProtonBackup, FilenBackup])
def test_every_saved_version_stays_reachable(tmp_path, monkeypatch, kind, seed):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    rng, serial = random.Random(seed), itertools.count()
    cloud, db = kind(rng), Database(tmp_path / "index.sqlite")
    folders = [Folder(str(tmp_path / f"nas{n}"), name) for n, name in enumerate(LAYOUTS[seed])]
    for folder in folders:
        Path(folder.path).mkdir()
        (Path(folder.path) / "anker").write_text("anker")
    src = Source("Doku", folders[0].path, "doku", id="job00001", require_mount=False, keep_days=0, cloud=cloud.info.id,
                 folder=folders[0].name, more=folders[1:])
    cfg, now = Config(sources=[src]), datetime(2026, 12, 1)
    target, fold = cloud_root(cfg, src), cloud.info.fold
    names = NAMES + (TWINS if cloud.info.folds_case else [])
    log = logging.getLogger("random")
    log.setLevel(logging.CRITICAL)
    saved = {}  # Pfad -> alle Inhalte, die je als aktueller Stand in der Cloud lagen

    def mirror():
        return {fold(p[len(target) + 1:]): v[-1][0] for p, v in cloud.files.items() if p.startswith(target + "/")}

    original_put = cloud.put

    def put(path, text, mtime):
        original_put(path, text, mtime)
        saved.setdefault(fold(path[len(target) + 1:]), set()).add(text)

    cloud.put = put
    for round_ in range(8):
        for _ in range(rng.randrange(5)):
            path, mtime = Path(folders[rng.randrange(len(folders))].path if len(folders) > 1 else folders[0].path) / rng.choice(names), 1.7e9 + rng.randrange(10**6)
            if rng.random() < 0.7:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(rng.choice(["gleich", "", f"inhalt {next(serial)}"]))
                os.utime(path, (mtime, mtime))
            else:
                path.unlink(missing_ok=True)
        now += timedelta(days=1)
        last = round_ == 7
        cloud.failing = 0.0 if last else rng.choice([0.0, 0.2, 0.5])
        stop_after = rng.randrange(1, 6) if not last and rng.random() < 0.3 else None
        steps = itertools.count(1)

        def progress(p):
            if stop_after and next(steps) > stop_after:
                raise Cancelled

        run_backup(cfg, db, cloud, log, progress, now)

        versions = db.versions_below(src.id, "")
        assert all(cloud.real(v.archive_path) in cloud.files for v in versions)
        roots = cfg.roots(src.cloud)
        assert all(v.archive_path.startswith({"changed": roots.archive, "deleted": roots.deleted}[v.kind] + "/") for v in versions)
        reachable = {(fold(v.relpath), cloud.files[cloud.real(v.archive_path)][-1][0]) for v in versions} | set(mirror().items())
        lost = {(p, t) for p, texts in saved.items() for t in texts} - reachable
        assert not lost, f"Runde {round_}"
    # Was nie bestätigt wurde und auf dem NAS schon wieder weg ist, darf in der Cloud übrig bleiben.
    here, there = {}, mirror()
    for folder in folders:
        for p in Path(folder.path).rglob("*"):
            if p.is_file():
                here.setdefault(fold((Path(folder.name) / p.relative_to(folder.path)).as_posix()), set()).add(p.read_text())
    assert all(there.get(name) in texts for name, texts in here.items())
