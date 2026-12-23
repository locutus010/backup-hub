"""Zufällige Änderungen, Fehler und Abbrüche: Jede je gesicherte Fassung bleibt erhalten und auffindbar."""
import itertools
import logging
import os
import random
from datetime import datetime, timedelta

import pytest

from protonback import engine
from protonback.config import Config, Source
from protonback.db import Database
from protonback.engine import Cancelled, run_backup
from protonback.proton import NotFoundError, ProtonError
from tests.test_sync_random import NAMES, Cloud

TARGET = "/my-files/backup/nas/doku"


class BackupCloud(Cloud):
    def exists(self, path):
        return path in self.files or path in self.folders

    def list(self, path):
        raise NotFoundError("Node not found")

    def upload_many(self, paths, folder):
        """Manchmal kommt die Datei an, aber die Bestätigung nicht."""
        self._maybe_fail()
        failed = super().upload_many(paths, folder)
        self._maybe_fail()
        return failed

    def move(self, path, folder):
        self._maybe_fail()
        if path not in self.files or folder not in self.folders:
            raise NotFoundError("Node not found")
        self.files[f"{folder}/{path.rsplit('/', 1)[1]}"] = self.files.pop(path)
        self._maybe_fail()

    def copy_many(self, items, folder):
        self._maybe_fail()
        failed = {}
        for uid, path in items.items():
            target = f"{folder}/{path.rsplit('/', 1)[1]}"
            if self.rng.random() < self.failing or target in self.files:
                failed[uid] = "zufälliger Fehler"
            else:
                self.files[target] = self.files[path][-1:]
        return failed


@pytest.mark.parametrize("seed", range(150))
def test_every_saved_version_stays_reachable(tmp_path, monkeypatch, seed):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    rng, serial = random.Random(seed), itertools.count()
    nas, cloud, db = tmp_path / "nas", BackupCloud(rng), Database(tmp_path / "index.sqlite")
    nas.mkdir()
    (nas / "anker").write_text("anker")
    src = Source("Doku", str(nas), "doku", id="job00001", require_mount=False, keep_days=0)
    cfg, now = Config(sources=[src]), datetime(2026, 12, 1)
    log = logging.getLogger("random")
    log.setLevel(logging.CRITICAL)
    saved = {}  # Pfad -> alle Inhalte, die je als aktueller Stand in der Cloud lagen

    def mirror():
        return {p[len(TARGET) + 1:]: v[-1][0] for p, v in cloud.files.items() if p.startswith(TARGET + "/")}

    original_put = cloud.put

    def put(path, text, mtime):
        original_put(path, text, mtime)
        saved.setdefault(path[len(TARGET) + 1:], set()).add(text)

    cloud.put = put
    for round_ in range(8):
        for _ in range(rng.randrange(5)):
            path, mtime = nas / rng.choice(NAMES), 1.7e9 + rng.randrange(10**6)
            if rng.random() < 0.7:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(rng.choice(["gleich", f"inhalt {next(serial)}"]))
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
        assert all(v.archive_path in cloud.files for v in versions)
        reachable = {(v.relpath, cloud.files[v.archive_path][-1][0]) for v in versions} | set(mirror().items())
        lost = {(p, t) for p, texts in saved.items() for t in texts} - reachable
        assert not lost, f"Runde {round_}"
    # Was nie bestätigt wurde und auf dem NAS schon wieder weg ist, darf in der Cloud übrig bleiben.
    assert {p.relative_to(nas).as_posix(): p.read_text() for p in nas.rglob("*") if p.is_file()}.items() <= mirror().items()
