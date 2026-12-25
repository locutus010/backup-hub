"""Zufällige Abfolgen auf beiden Seiten: Am Ende sind sie gleich, und kein Inhalt geht je verloren."""
import hashlib
import itertools
import logging
import os
import random
import shutil
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from backup_hub import engine, syncer
from backup_hub.cloud import CLOUDS, Cloud, CloudError, Node, NotFoundError
from backup_hub.config import Config, SyncPair
from backup_hub.db import Database
from backup_hub.syncer import run_sync

ROOT = "/my-files/S"
NAMES = ["a.txt", "b", "o/a.txt", "o/c.txt", "o/p/d.txt", "q/e.txt"]


class MemoryCloud(Cloud):
    """Verhält sich wie Proton Drive, nur im Speicher und damit schnell genug für hunderte Läufe."""

    info = CLOUDS["proton"]

    def __init__(self, rng):
        super().__init__()
        self.rng, self.failing = rng, 0.0
        self.folders, self.files, self.trashed = {"/my-files", ROOT}, {}, []

    def real(self, path):
        return path

    def _maybe_fail(self):
        if self.rng.random() < self.failing:
            raise CloudError("zufälliger Fehler")

    def put(self, path, text, mtime):
        self.ensure_folder(path.rsplit("/", 1)[0])
        self.files.setdefault(path, []).append((text, mtime))

    def drop(self, path):
        inside = lambda p: p == path or p.startswith(path + "/")
        self.trashed += [v for p, v in self.files.items() if inside(p)]
        self.files = {p: v for p, v in self.files.items() if not inside(p)}
        self.folders = {p for p in self.folders if not inside(p)}

    def check_session(self):
        return True

    def _nodes(self, path):
        if path not in self.folders:
            raise NotFoundError("Node not found")
        inside = lambda p: p.rsplit("/", 1)[0] == path
        out = [Node(p.rsplit("/", 1)[1], "folder", p) for p in self.folders if inside(p)]
        for p, versions in self.files.items():
            if inside(p):
                text, mtime = versions[-1]
                sha1 = hashlib.sha1(text.encode()).hexdigest()
                out.append(Node(p.rsplit("/", 1)[1], "file", p, len(text), mtime, sha1, sha1))
        return out

    def exists(self, path):
        return path in self.files or path in self.folders

    def ensure_folder(self, path):
        parts = path.split("/")
        self.folders |= {"/".join(parts[:i]) for i in range(2, len(parts) + 1)}

    def upload_many(self, paths, folder):
        self._maybe_fail()
        failed = {}
        for p in paths:
            if self.rng.random() < self.failing:
                failed[p.name] = "zufälliger Fehler"
            else:
                self.put(f"{folder}/{p.name}", p.read_text(), p.stat().st_mtime)
        return failed

    def upload(self, path, folder):
        if self.upload_many([path], folder):
            raise CloudError("zufälliger Fehler")

    def uploaded_mark(self, path, size, sha1):
        return sha1

    def archive_many(self, items, folder):
        raise NotImplementedError

    def move(self, path, folder):
        raise NotImplementedError

    def download_many(self, paths, folder):
        self._maybe_fail()
        for p in paths:
            (folder / p.rsplit("/", 1)[1]).write_text(self.files[p][-1][0])

    def trash_many(self, items):
        failed = {}
        for uid, path in items.items():
            if self.rng.random() < self.failing:
                failed[uid] = "zufälliger Fehler"
            else:
                self.drop(path)
        return failed

    def trash(self, path):
        self._maybe_fail()
        self.drop(path)


class FilenMemory(MemoryCloud):
    """Verhält sich wie Filen: keine Prüfsummen, neue Kennung je Upload, Namen ohne Groß- und Kleinschreibung."""

    info = CLOUDS["filen"]

    def __init__(self, rng):
        super().__init__(rng)
        self.uids, self.serial, self.marks = {}, itertools.count(1), {}

    def real(self, path):
        """Vorhandene Schreibweise, sonst die gewünschte unter dem vorhandenen Ordner."""
        if not path:
            return ""
        above, _, name = path.rpartition("/")
        path = f"{self.real(above)}/{name}"
        return next((p for p in [*self.files, *self.folders] if p.lower() == path.lower()), path)

    def put(self, path, text, mtime):
        there = self.real(path)
        path = f"{self.real(path.rpartition('/')[0])}/{path.rpartition('/')[2]}"
        if there != path and there in self.files:
            self.files[path] = self.files.pop(there)
        super().put(path, text, mtime)
        self.uids[path] = f"k{next(self.serial)}"

    def drop(self, path):
        super().drop(self.real(path))

    def _nodes(self, path):
        return [replace(n, uid=self.uids[f"{self.real(path)}/{n.name}"], mark="rev:" + self.uids[f"{self.real(path)}/{n.name}"],
                        sha1="") if n.kind == "file" else n for n in super()._nodes(self.real(path))]

    def exists(self, path):
        return super().exists(self.real(path))

    def ensure_folder(self, path):
        parts = path.split("/")
        for i in range(2, len(parts) + 1):
            self.folders.add(self.real("/".join(parts[:i])))

    def upload_many(self, paths, folder):
        self.marks = {}
        failed = super().upload_many(paths, folder)
        self.marks = {f"{folder}/{p.name}": "rev:" + self.uids[self.real(f"{folder}/{p.name}")]
                      for p in paths if p.name not in failed}
        return failed

    def uploaded_mark(self, path, size, sha1):
        return self.marks[path]

    def download_many(self, paths, folder):
        super().download_many([self.real(p) for p in paths], folder)


TWINS = ["A.txt", "O/a.txt", "q/E.txt"]


@pytest.mark.parametrize("seed", range(150))
@pytest.mark.parametrize("kind, names", [(MemoryCloud, NAMES), (FilenMemory, NAMES), (FilenMemory, NAMES + TWINS)],
                         ids=["proton", "filen", "filen-zwillinge"])
def test_random_history(tmp_path, monkeypatch, kind, names, seed):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    rng, serial = random.Random(seed), itertools.count()
    nas, cloud = tmp_path / "nas", kind(rng)
    nas.mkdir()
    (nas / "anker").write_text("anker")
    db = Database(tmp_path / "index.sqlite")
    cfg = Config(sync=[SyncPair("s", str(nas), ROOT, require_mount=False, cloud=cloud.info.id)])
    now = datetime(2026, 12, 1)
    log = logging.getLogger("random")
    log.setLevel(logging.CRITICAL)

    def everything():
        found = {p.read_text() for p in nas.rglob("*") if p.is_file()}
        return found | {t for versions in [*cloud.files.values(), *cloud.trashed] for t, _ in versions}

    def edit():
        name, mtime = rng.choice(names), 1.7e9 + rng.randrange(10**6)
        text = rng.choice(["gleich", f"inhalt {next(serial)}"])
        path = nas / name
        match rng.randrange(5):
            case 0 | 1:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                os.utime(path, (mtime, mtime))
            case 2:
                cloud.put(f"{ROOT}/{name}", text, mtime)
            case 3:
                path.unlink(missing_ok=True)
                if rng.random() < 0.3:
                    shutil.rmtree(path.parent, ignore_errors=True) if "/" in name else None
            case 4:
                cloud.drop(f"{ROOT}/{name}" if rng.random() < 0.7 or "/" not in name else f"{ROOT}/{name.split('/')[0]}")

    def sides():
        local = {p.relative_to(nas).as_posix(): p.read_text() for p in nas.rglob("*")
                 if p.is_file() and ".backup-hub" not in p.parts}
        return local, {p[len(ROOT) + 1:]: v[-1][0] for p, v in cloud.files.items()}

    def uids():
        """Bei Filen ist auch derselbe Inhalt, neu hochgeladen, eine Änderung. Proton zeigt sie an der Prüfsumme nicht."""
        return {p[len(ROOT) + 1:]: uid for p, uid in getattr(cloud, "uids", {}).items() if p in cloud.files}

    def check(agreed, known, here, there, uid_there):
        """Soll-Ergebnis unabhängig vom Code: Wer etwas geändert hat, setzt sich durch."""
        local, remote = sides()
        assert local == remote
        for name in agreed.keys() | here.keys() | there.keys():
            a, h, t = agreed.get(name), here.get(name), there.get(name)
            if h == a or h == t:
                assert local.get(name) == t, name
            elif t is None or (t == a and uid_there.get(name) == known.get(name)):
                assert local.get(name) == h, name
            elif h is None:
                assert local.get(name) == t, name
            else:
                copies = {v for k, v in local.items() if k == name or "(Konflikt" in k}
                assert local[name] in (h, t) and {h, t} <= copies, name

    agreed, known = None, {}  # gemeinsamer Stand nach einem fehlerfreien Lauf, dazu die Kennungen

    def sync(progress=None):
        nonlocal now, agreed, known
        now += timedelta(minutes=1)
        before, start = everything(), (*sides(), uids())
        try:
            result = run_sync(cfg, db, cloud, log, now=now, on_progress=progress)
        except KeyboardInterrupt:
            result = None
        assert before <= everything(), "Inhalt verloren"
        clean = result and result.status == "ok"
        if clean and agreed is not None and names is NAMES:
            check(agreed, known, *start)
        agreed, known = sides()[0] if clean else None, uids()
        return result

    sync()
    for _ in range(8):
        for _ in range(rng.randrange(6)):
            edit()
        cloud.failing = rng.choice([0, 0, 0.3])
        stop_at = rng.choice([None, None, 1, 2])

        def interrupt(progress):
            if stop_at and progress.done >= stop_at:
                raise KeyboardInterrupt

        sync(interrupt)
    cloud.failing = 0
    assert sync().status == "ok"
    last = sync()
    local, remote = sides()
    assert (last.uploaded, last.downloaded, last.deleted_local, last.deleted_remote, last.conflicts, last.failed) == (0,) * 6
    folders = {p.relative_to(nas).as_posix() for p in nas.rglob("*") if p.is_dir() and ".backup-hub" not in p.parts}
    cloud_folders = {p[len(ROOT) + 1:] for p in cloud.folders if p.startswith(ROOT + "/")}
    if names is not NAMES:  # Zwillinge bleiben auf beiden Seiten, wie sie sind; alles andere muss gleich sein
        spelled = {}
        for name in local.keys() | remote.keys() | folders | cloud_folders:
            parts = name.split("/")
            for i in range(1, len(parts) + 1):
                spelled.setdefault("/".join(parts[:i]).lower(), set()).add("/".join(parts[:i]))
        for name in local.keys() | remote.keys():
            parts = name.split("/")
            if all(len(spelled["/".join(parts[:i]).lower()]) == 1 for i in range(1, len(parts) + 1)):
                assert local.get(name) == remote.get(name), name
        return
    assert local == remote
    assert folders == cloud_folders
