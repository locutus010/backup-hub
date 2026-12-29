"""Dateien und alte Fassungen eines Jobs ansehen, laden und auf das NAS zurückholen."""
from __future__ import annotations

import errno
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from backup_hub import engine
from backup_hub.cloud import Cloud, CloudError, Node, NotFoundError
from backup_hub.config import Config, Job, Source, SyncPair
from backup_hub.db import Database, Version
from backup_hub.diff import ARCHIVE_FORMAT, WORK_DIR, file_sha1
from backup_hub.trees import RemoteFile, remote_file

RESERVE = 1_000_000_000  # so viel bleibt beim Herunterladen immer frei
STALE_SECONDS = 86400
CONFLICT = re.compile(r" \(Konflikt \d{4}-\d\d-\d\d(?: \d+)?\)")
TRASH = "papierkorb"


class NotAllowed(ValueError):
    pass


class NoSpace(Exception):
    pass


class Missing(NotFoundError):
    """Mit einer Meldung, die so in der Oberfläche stehen kann."""


@dataclass
class Entry:
    name: str
    kind: str  # folder, file oder other (etwa Proton Docs, nicht ladbar)
    size: int | None = None
    modified: float | None = None
    versions: int = 0
    deleted: bool = False
    conflict: bool = False


def safe_relpath(text: str) -> str:
    if "\0" in text or {"", ".", "..", WORK_DIR} & set(text.split("/")):
        raise NotAllowed("Ungültiger Pfad.")
    return text


def _cloud_root(cfg: Config, job: Job) -> str:
    return engine.cloud_root(cfg, job) if isinstance(job, Source) else job.remote_path.rstrip("/")


def _nodes(client: Cloud, folder: str) -> dict[str, Node]:
    """Inhalt eines Cloud-Ordners, ohne Namen, die es auf dem NAS nicht geben kann."""
    return {node.name: node for node in client.nodes(folder)
            if node.name not in (None, "", ".", "..", WORK_DIR) and "/" not in node.name and "\0" not in node.name}


# --- Ansehen

def list_folder(cfg: Config, job: Job, db: Database, client: Cloud, folder: str) -> list[Entry]:
    if folder:
        safe_relpath(folder)
    prefix = f"{folder}/" if folder else ""
    old = db.versions_below(job.id, folder)
    try:
        nodes = _nodes(client, f"{_cloud_root(cfg, job)}/{folder}".rstrip("/"))
    except NotFoundError:
        if folder and not old:
            raise Missing("Diesen Ordner gibt es dort nicht.")
        nodes = {}
    counts = Counter(v.relpath for v in old)
    entries = {}
    for name, node in nodes.items():
        if node.kind == "folder":
            entries[name] = Entry(name, "folder")
        elif there := remote_file(name, node):
            entries[name] = Entry(name, "file", there.size, there.mtime, counts[prefix + name],
                                  conflict=bool(CONFLICT.search(name)))
        else:
            entries[name] = Entry(name, "other")
    for version in old:  # neueste zuerst
        name, _, below = version.relpath[len(prefix):].partition("/")
        if name in entries:
            continue
        if below:
            entries[name] = Entry(name, "folder", deleted=True)
        else:
            entries[name] = Entry(name, "file", version.size, versions=counts[version.relpath], deleted=True)
    return sorted(entries.values(), key=lambda e: (e.kind != "folder", e.name.casefold(), e.name))


def history(cfg: Config, job: Job, db: Database, client: Cloud, relpath: str) -> list[dict]:
    safe_relpath(relpath)
    old = db.versions(job.id, relpath)
    items = [{"id": v.id, "saved_at": v.saved_at or v.replaced_at, "size": v.size, "kind": v.kind}
             for v in old]
    try:
        there = _find(client, f"{_cloud_root(cfg, job)}/{relpath}")
    except NotFoundError:
        if not items:
            raise
        return items
    saved_at = (isinstance(job, Source) and db.uploaded_at(engine.index_key(cfg, job), relpath)
                or datetime.fromtimestamp(there.mtime).astimezone().isoformat())
    if old and old[0].sha1 and old[0].sha1 == there.sha1:
        items = items[1:]  # nach einem gescheiterten Upload liegt der aktuelle Stand schon im Archiv
    return [{"id": None, "saved_at": saved_at, "size": there.size, "kind": "current"}, *items]


def _find(client: Cloud, cloud_path: str) -> RemoteFile:
    folder, _, name = cloud_path.rpartition("/")
    try:
        nodes = _nodes(client, folder)
        fold = client.info.fold
        node = nodes.get(name) or next((n for n in nodes.values() if fold(n.name) == fold(name)), None)
    except NotFoundError:
        node = None
    there = remote_file(name, node) if node else None
    if not there:
        raise Missing("Diese Datei gibt es dort nicht mehr.")
    return there


# --- Laden

def _version(db: Database, job: Job, relpath: str, number: int | None) -> Version | None:
    if number is None:
        return None
    version = db.version(number)
    if not version or (version.job, version.relpath) != (job.id, relpath):
        raise Missing("Diese Version gibt es nicht mehr.")
    return version


def fetch(cfg: Config, job: Job, db: Database, client: Cloud, relpath: str, version: int | None,
          folder: Path) -> Path:
    """Lädt eine Fassung in den leeren Ordner und prüft ihren Inhalt."""
    safe_relpath(relpath)
    old = _version(db, job, relpath, version)
    cloud_path = old.archive_path if old else f"{_cloud_root(cfg, job)}/{relpath}"
    there = _find(client, cloud_path)
    if shutil.disk_usage(folder).free < there.size + RESERVE:
        raise NoSpace("Dafür ist auf dem NAS nicht genug Platz frei.")
    client.download_many([cloud_path], folder)
    path = folder / there.path
    if not path.is_file():
        raise CloudError("Die CLI hat keine Datei geliefert")
    if there.sha1 and file_sha1(path) != there.sha1:
        raise CloudError("Prüfsumme des Downloads stimmt nicht")
    os.utime(path, (there.mtime, there.mtime))
    return path


# --- Zurück aufs NAS

def restore(cfg: Config, job: Job, db: Database, client: Cloud, relpath: str, version: int | None) -> str:
    """Legt eine Fassung aufs NAS, bei belegtem Namen daneben. Liefert den Pfad im Job-Ordner."""
    safe_relpath(relpath)
    old = _version(db, job, relpath, version)
    moment = datetime.fromisoformat(old.saved_at or old.replaced_at).astimezone() if old else None
    prefix, inside = "", relpath
    if isinstance(job, Source):
        place = job.folder_of(relpath)
        if place is None or relpath.split("/")[0] in {f.name for f in db.left_folders(job.id) if f.path}:
            raise ValueError("Der NAS-Ordner dieser Datei gehört nicht mehr zum Job. Lade sie stattdessen herunter.")
        if place.name:
            prefix, inside = f"{place.name}/", relpath[len(place.name) + 1:]
        root = _writable_root(job, place.path)
    else:
        root = _writable_root(job, job.local_path)
    _parent(root, inside)
    try:
        work = _work(root)
        for leftover in work.glob("restore-*"):  # von einem harten Abbruch
            if leftover.lstat().st_mtime < time.time() - STALE_SECONDS:
                shutil.rmtree(leftover, ignore_errors=True)
        with tempfile.TemporaryDirectory(dir=work, prefix="restore-") as tmp:
            source = fetch(cfg, job, db, client, relpath, version, Path(tmp))
            stamp = moment or datetime.fromtimestamp(source.stat().st_mtime)
            return prefix + _place(root, source, inside, f"{stamp:%Y-%m-%d %H-%M}")
    except OSError as exc:
        raise _explained(exc)


def nas_trash(job: SyncPair) -> list[dict]:
    """Was der Sync auf dem NAS gelöscht hat, Neuestes zuerst."""
    trash = Path(job.local_path) / WORK_DIR / TRASH
    if trash.is_symlink() or trash.parent.is_symlink() or not trash.is_dir():
        return []
    found = []
    for stamp in sorted((p.name for p in trash.iterdir() if _is_stamp(p.name) and not p.is_symlink()), reverse=True):
        found += [{"stamp": stamp, "relpath": relpath, "size": st.size}
                  for relpath, st in sorted(engine.scan_source(trash / stamp).items())]
    return found


def put_back(job: SyncPair, stamp: str, relpath: str) -> str:
    safe_relpath(relpath)
    if not _is_stamp(stamp):
        raise NotAllowed("Ungültiger Zeitpunkt.")
    root = _writable_root(job, job.local_path)
    folder = root / WORK_DIR / TRASH / stamp
    source = folder / relpath
    if os.path.realpath(source.parent) != os.path.join(os.path.realpath(root), source.parent.relative_to(root)):
        raise NotAllowed("Der Pfad führt aus dem Papierkorb heraus.")
    if source.is_symlink() or not source.is_file():
        raise Missing("Diese Datei liegt nicht mehr im Papierkorb.")
    try:
        return _place(root, source, relpath, f"{datetime.strptime(stamp, ARCHIVE_FORMAT):%Y-%m-%d %H-%M}")
    except OSError as exc:
        raise _explained(exc)


def _is_stamp(name: str) -> bool:
    try:
        return datetime.strptime(name, ARCHIVE_FORMAT).strftime(ARCHIVE_FORMAT) == name
    except ValueError:
        return False


def _writable_root(job: Job, path: str) -> Path:
    root = Path(path)
    if not root.is_dir() or job.require_mount and not engine.is_mounted(path):
        raise ValueError("Der NAS-Ordner ist nicht eingebunden.")
    return root


def _work(root: Path) -> Path:
    work = root / WORK_DIR
    if work.is_symlink():
        raise NotAllowed(f"{WORK_DIR} darf kein Symlink sein.")
    work.mkdir(exist_ok=True)
    return work


def _parent(root: Path, relpath: str) -> Path:
    """Zielordner. Ein Symlink im Weg führte an einen Ort außerhalb des Jobs."""
    parts = Path(relpath).parent.parts
    parent = root.joinpath(*parts)
    if os.path.realpath(parent) != os.path.join(os.path.realpath(root), *parts):
        raise NotAllowed("Der Zielordner liegt außerhalb des Jobs.")
    return parent


def _place(root: Path, source: Path, relpath: str, stamp: str) -> str:
    """Verschiebt source an einen freien Platz. Überschreibt nie."""
    wanted = Path(relpath)
    _parent(root, relpath).mkdir(parents=True, exist_ok=True)
    number = 0
    while True:
        extra = f", {number}" if number > 1 else ""
        name = wanted.with_name(f"{wanted.stem} (Stand {stamp}{extra}){wanted.suffix}") if number else wanted
        try:
            os.close(os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY))  # Platz belegen
        except FileExistsError:
            number += 1
            continue
        try:
            os.replace(source, root / name)
        except OSError:
            (root / name).unlink()
            raise
        return name.as_posix()


def _explained(exc: OSError) -> ValueError:
    if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        return ValueError("Dieser NAS-Ordner ist nur lesbar eingebunden. Lade die Datei stattdessen herunter.")
    if exc.errno == errno.ENAMETOOLONG:
        return ValueError("Der Dateiname ist zu lang für eine zweite Fassung. Lade die Datei stattdessen herunter.")
    return ValueError(f"Auf dem NAS nicht möglich: {exc.strerror or exc}")
