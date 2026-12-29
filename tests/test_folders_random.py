"""Ordner kommen, gehen und kehren zurück: Nie verschwindet dabei etwas aus dem Backup, und am Ende ist alles gesichert."""
import itertools
import logging
import os
import random
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backup_hub import config, engine, service
from backup_hub.config import Config, Source
from backup_hub.engine import cloud_root, run_backup
from backup_hub.service import Service
from tests.test_backup_random import FilenBackup, ProtonBackup

# Gleiche Namen an verschiedenen Orten, dazu Dateien, die wie ein Unterordner heißen.
FOLDERS = ["a", "x/doku", "y/doku", "z/Doku", "bilder"]
NAMES = ["1.txt", "tief/2.txt", "doku/3.txt", "Doku/4.txt", "bilder/5.txt", "doku (2)/6.txt"]


@pytest.mark.parametrize("seed", range(60))
@pytest.mark.parametrize("kind", [ProtonBackup, FilenBackup])
def test_folders_come_and_go(tmp_path, monkeypatch, kind, seed):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    rng, serial, log = random.Random(seed), itertools.count(), logging.getLogger("random")
    log.setLevel(logging.CRITICAL)
    cloud, hub, now = kind(rng), Service(tick_seconds=3600), datetime(2026, 12, 1)
    fold, root = cloud.info.fold, tmp_path / "nas"
    for folder in FOLDERS:
        (root / folder).mkdir(parents=True)
        (root / folder / "anker").write_text(f"anker {folder}")
    first = str(root / rng.choice(FOLDERS))
    config.save(Config(sources=[Source("B", first, "b", id="j1", require_mount=False, keep_days=0, cloud=cloud.info.id)]))
    load = lambda: config.load().sources[0]
    target = cloud_root(config.load(), load())
    below = lambda: {fold(p[len(target) + 1:]): v[-1][0] for p, v in cloud.files.items() if p.startswith(target + "/")}
    ever = {}
    original_put = cloud.put

    def put(path, text, mtime):
        original_put(path, text, mtime)
        ever.setdefault(fold(path[len(target) + 1:]), set()).add(text)

    cloud.put = put
    for round_ in range(9):
        last = round_ == 8
        for _ in range(rng.randrange(6)):
            path = root / rng.choice(FOLDERS) / rng.choice(NAMES)
            if rng.random() < .7:
                path.parent.mkdir(parents=True, exist_ok=True)
                number = next(serial)
                path.write_text(f"inhalt {number}")
                os.utime(path, (1.7e9 + 10 * number,) * 2)  # ohne Prüfsummen zählen Größe und Sekunde
            else:
                path.unlink(missing_ok=True)
        old, before = load(), below()
        if rng.random() < .6:
            known = {f.path: f.name for f in old.folders}
            chosen = [str(root / f) for f in rng.sample(FOLDERS, rng.randint(1, len(FOLDERS)))]
            one, *more = hub.arrange([(path, known.get(path)) for path in chosen], old)
            hub.update_job(replace(old, local_path=one.path, folder=one.name, more=more))
            assert [f.path for f in load().folders] == chosen
            assert all(known[f.path] == f.name for f in load().folders if f.path in known)
        job, now = load(), now + timedelta(days=1)
        cloud.failing = 0.0 if last else rng.choice([0.0, 0.3])
        with closing(service.open_db()) as db:
            result = run_backup(config.load(), db, cloud, log, now=now)
            versions = db.versions_below("j1", "")
            gone = {f.name for f in db.left_folders("j1") if f.path and f.name}
        after = below()
        # Was zu einem entfernten Ordner gehört, rührt der Lauf nicht an.
        names = {fold(f.name) for f in job.folders if f.name}
        if not any(f.name == "" for f in job.folders):
            for path, text in before.items():
                assert path.split("/")[0] in names or after.get(path) == text, path
        assert not names & {fold(name) for name in gone}
        reachable = {(fold(v.relpath), cloud.files[cloud.real(v.archive_path)][-1][0]) for v in versions} | set(after.items())
        assert not {(p, t) for p, texts in ever.items() for t in texts} - reachable
    skipped = 0
    for folder in job.folders:
        for p in Path(folder.path).rglob("*"):
            if p.is_file():
                rel = p.relative_to(folder.path).as_posix()
                if not folder.name and fold(rel.split("/")[0]) in names:
                    skipped += 1
                    continue
                twins = {q.read_text() for q in Path(folder.path).rglob("*") if q.is_file() and fold(q.relative_to(folder.path).as_posix()) == fold(rel)}
                assert below().get(fold(f"{folder.name}/{rel}" if folder.name else rel)) in twins
                skipped += len(twins) > 1 and (len(twins) - 1) / len(twins)
    assert result.status == ("ok_with_errors" if skipped else "ok") and result.failed == round(skipped)
