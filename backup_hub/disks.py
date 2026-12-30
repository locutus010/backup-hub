"""Backup auf eine eingehängte Festplatte: Platten finden und einrichten, und der Client für ein Backup darauf.

Eine Platte gilt nur mit ihrer Kennung. Ist sie abgezogen, bleibt ihr Ordner als gewöhnlicher, beschreibbarer Ordner des NAS zurück.
Der Entwurf steht in docs/superpowers/specs/2026-12-28-festplatte-design.md.
"""
from __future__ import annotations

import errno
import json
import os
import re
import secrets
import shutil
import stat
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Iterator

from backup_hub.cloud import CLOUDS, Cloud, CloudError, Node, NotFoundError, TargetMissing, TargetProblem

MARKER = ".backup-hub-platte.json"
HOME = "backup-hub"
DRAFTS = ".unfertig"
VERSIONS = {path.rsplit("/", 1)[1] for path in (CLOUDS["disk"].archive, CLOUDS["disk"].deleted)}
IDENTITY = re.compile(r"[0-9a-f]{16}")
BLOCK = 1024 * 1024
RESERVE = 16 * BLOCK  # bleibt immer frei, für die Verwaltung des Dateisystems
NO_FSYNC = (errno.EINVAL, errno.EBADF, errno.ENOTSUP)  # manche Dateisysteme sichern Ordner nicht einzeln
GONE = (errno.ENODEV, errno.ENXIO, errno.ENOTCONN, errno.ESTALE)


@dataclass(frozen=True)
class Disk:
    id: str  # "" = angeschlossen, aber noch nicht eingerichtet
    name: str  # Ordner unter /mnt/disks
    path: Path
    free: int
    total: int


# --- Finden und einrichten

def _root() -> Path | None:
    folder = os.environ.get("BACKUP_HUB_DISK_ROOT")
    return Path(folder) if folder else None


def is_mount(path: Path) -> bool:
    return os.path.ismount(path)


def _device(path: Path) -> int:
    return os.stat(path).st_dev


def _free(path: Path) -> int:
    return shutil.disk_usage(path).free


def mapped() -> bool:
    """Ist /mnt/disks überhaupt in den Container eingebunden?"""
    root = _root()
    return bool(root) and is_mount(root)


def _identity(folder: Path) -> str:
    try:
        found = json.loads((folder / MARKER).read_text())["id"]
    except (OSError, ValueError, TypeError, KeyError):
        return ""
    return found if isinstance(found, str) and IDENTITY.fullmatch(found) else ""


def found() -> list[Disk]:
    """Alle angeschlossenen Platten. Ein Ordner ohne Einhängepunkt ist keine."""
    root, disks = _root(), []
    try:
        folders = sorted(root.iterdir()) if root else []
    except OSError:
        return []
    for folder in folders:
        try:
            if folder.is_symlink() or not folder.is_dir() or not is_mount(folder):
                continue
            usage = shutil.disk_usage(folder)
        except OSError:
            continue
        disks.append(Disk(_identity(folder), folder.name, folder, usage.free, usage.total))
    return disks


def present(disk_id: str) -> bool:
    return any(disk.id == disk_id for disk in found()) if disk_id else False


def locate(disk_id: str, name: str) -> Disk:
    matches = [disk for disk in found() if disk_id and disk.id == disk_id]
    if not matches:
        raise TargetMissing(f"Die Platte „{name}“ ist nicht angeschlossen.")
    if len(matches) > 1:
        raise TargetProblem(f"Zwei angeschlossene Platten haben dieselbe Kennung: {' und '.join(d.name for d in matches)}. "
                            "Häng eine davon aus.")
    return matches[0]


def set_up(name: str) -> Disk:
    """Gibt einer angeschlossenen Platte ihre Kennung. Eine schon eingerichtete behält sie."""
    disk = next((d for d in found() if d.name == name), None)
    if not disk:
        raise TargetMissing(f"Die Platte „{name}“ ist nicht angeschlossen.")
    if disk.id:
        return disk
    identity, draft = secrets.token_hex(8), disk.path / f"{MARKER}.{secrets.token_hex(4)}"
    try:
        with draft.open("x") as fh:
            json.dump({"id": identity, "hinweis": "Daran erkennt Backup Hub diese Platte. Bitte nicht löschen."}, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.rename(draft, disk.path / MARKER)
        _sync_folder(disk.path)
    except OSError as exc:
        with suppress(OSError):
            draft.unlink()
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise CloudError(f"Backup Hub darf auf „{name}“ nicht schreiben. Im Terminal des NAS hilft: chown 99:100 \"/mnt/disks/{name}\"")
        raise CloudError(f"Die Platte „{name}“ ließ sich nicht einrichten: {exc.strerror}")
    return replace(disk, id=identity)


class Watch:
    """Sieht nach, welche Platten da sind. Hängt eine defekte Platte, wartet niemand auf sie, es gilt dann der letzte Stand."""

    def __init__(self, patience: float = 1.0):
        self._patience, self._lock = patience, threading.Lock()
        self._seen: list[Disk] = []
        self.ready = False  # hat die erste Suche schon geantwortet?
        self._done: threading.Event | None = None

    def look(self) -> list[Disk]:
        with self._lock:
            done, patience = self._done, 0.0
            if done is None:
                done, patience = threading.Event(), self._patience
                self._done = done
                threading.Thread(target=self._refresh, args=(done,), daemon=True).start()
        done.wait(patience)
        return self._seen

    def _refresh(self, done: threading.Event) -> None:
        try:
            self._seen = found()
            self.ready = True
        finally:
            with self._lock:
                self._done = None
            done.set()


# --- Der Client

def _sync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in NO_FSYNC:
            raise
    finally:
        os.close(fd)


def _blocks(fh: BinaryIO) -> Iterator[bytes]:
    while block := fh.read(BLOCK):
        yield block


class DiskClient(Cloud):
    info = CLOUDS["disk"]

    def __init__(self, disk_id: str, name: str, cancel: threading.Event | None = None):
        super().__init__(cancel)
        self._id, self._name = disk_id, name
        self._path: Path | None = None
        self._device = 0
        self._broken: TargetProblem | None = None  # danach hilft kein weiterer Versuch
        self._drafts: Path | None = None

    # --- Dieselbe Platte wie am Anfang?

    def _base(self) -> Path:
        if self._broken:
            raise self._broken
        if not self._path:
            disk = locate(self._id, self._name)
            self._path, self._device = disk.path, _device(disk.path)
            self.info = replace(self.info, label=f"Platte „{disk.name}“", folds_case=(disk.path / MARKER.upper()).exists())
        else:
            self._still_there()
        return self._path

    def _still_there(self) -> None:
        try:
            same = _device(self._path) == self._device
        except OSError:
            same = False
        if not same:
            self._broken = TargetMissing(f"Die Platte „{self._name}“ wurde während des Laufs getrennt.")
            raise self._broken

    @contextmanager
    def _on_disk(self) -> Iterator[None]:
        """Übersetzt Fehler der Platte. Was alle weiteren Dateien genauso träfe, beendet den Lauf."""
        try:
            yield
        except OSError as exc:
            self._still_there()
            reason = {errno.ENOSPC: f"Auf der Platte „{self._name}“ ist kein Platz mehr.",
                      errno.EDQUOT: f"Auf der Platte „{self._name}“ ist kein Platz mehr.",
                      errno.EIO: f"Die Platte „{self._name}“ meldet Fehler beim Lesen oder Schreiben. Prüfe sie, bevor du ihr weiter vertraust.",
                      errno.EROFS: f"Die Platte „{self._name}“ ist schreibgeschützt eingehängt. Oft liegt das an einem Fehler im Dateisystem.",
                      }.get(exc.errno) or (exc.errno in GONE and f"Die Platte „{self._name}“ antwortet nicht mehr.")
            if reason:
                self._broken = TargetProblem(reason)
                raise self._broken
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                raise NotFoundError("Auf der Platte nicht gefunden")
            raise CloudError({errno.EINVAL: "Dieser Dateiname geht auf dieser Platte nicht",
                              errno.ENAMETOOLONG: "Dieser Dateiname ist für diese Platte zu lang",
                              errno.EFBIG: "Die Datei ist zu groß für das Dateisystem dieser Platte",
                              errno.EACCES: "Backup Hub darf hier auf der Platte nicht schreiben"}.get(exc.errno, exc.strerror or str(exc)))

    def _place(self, path: str, folder: bool = False) -> Path:
        """Ort auf der Platte. Symlinks darauf könnten hinausführen, ihnen folgt der Client nie."""
        parts = path.removeprefix("/").split("/")
        if parts[0] != HOME or {"", ".", ".."} & set(parts):
            raise CloudError(f"Ungültiger Ort auf der Platte: {path}")
        place = self._base()
        for i, part in enumerate(parts, 1):
            place = place / part
            if (i < len(parts) or folder) and place.is_symlink():
                raise CloudError(f"Auf der Platte ist ein Symlink im Weg: {'/'.join(parts[:i])}")
        return place

    # --- Ansehen

    def check_session(self) -> bool:
        base = self._base()
        home = base / HOME
        if not os.access(home if home.exists() else base, os.W_OK | os.X_OK):
            raise TargetProblem(f"Backup Hub darf auf die Platte „{self._name}“ nicht schreiben. Im Terminal des NAS hilft: "
                                f"chown -R 99:100 \"/mnt/disks/{base.name}/{HOME}\"")
        return True

    def _nodes(self, path: str) -> list[Node]:
        place, nodes = self._place(path, folder=True), []
        with self._on_disk(), os.scandir(place) as entries:
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                kind = "folder" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
                nodes.append(Node(entry.name, kind, f"{path.rstrip('/')}/{entry.name}", 0 if kind == "folder" else st.st_size,
                                  st.st_mtime, "", f"{st.st_size}:{st.st_mtime_ns}"))
        self._still_there()
        return nodes

    def exists(self, path: str) -> bool:
        return os.path.lexists(self._place(path))

    def inventory(self, path: str) -> dict[str, int]:
        root, sizes = self._place(path, folder=True), {}

        def stop(exc: OSError) -> None:
            raise exc

        with self._on_disk():
            if root.is_dir():
                for folder, _, names in os.walk(root, onerror=stop):
                    self.check_cancelled()
                    for name in names:
                        st = os.lstat(os.path.join(folder, name))
                        if stat.S_ISREG(st.st_mode):
                            sizes[os.path.relpath(os.path.join(folder, name), root)] = st.st_size
        self._still_there()  # eine abgezogene Platte sähe leer aus
        return sizes

    def room(self) -> int:
        base = self._base()
        with self._on_disk():
            return max(0, _free(base) - RESERVE)

    # --- Schreiben

    def ensure_folder(self, path: str) -> None:
        place, base = self._place(path, folder=True), self._base()
        with self._on_disk():
            missing = []
            while place != base and not place.is_dir():
                missing.append(place)
                place = place.parent
            for folder in reversed(missing):
                self._still_there()
                try:
                    folder.mkdir()
                except FileExistsError:
                    raise CloudError(f"Auf der Platte liegt eine Datei mit dem Namen des Ordners: {folder.name}")
                _sync_folder(folder.parent)

    def _draft_folder(self) -> Path:
        if not self._drafts:
            path = f"/{HOME}/{DRAFTS}"
            self.ensure_folder(path)
            drafts = self._place(path, folder=True)
            with self._on_disk():
                for leftover in drafts.iterdir():  # von einem harten Abbruch; immer nur ein Backup läuft
                    leftover.unlink()
            self._drafts = drafts
        return self._drafts

    def upload(self, local: Path, folder: str) -> None:
        failed = self.upload_many([local], folder)
        if failed:
            raise CloudError(failed[local.name])

    def upload_many(self, paths: list[Path], folder: str) -> dict[str, str]:
        """Erst alle Kopien auf die Platte bringen und sichern, dann umbenennen: So gibt es nie eine halbe Datei am Ziel."""
        self.ensure_folder(folder)
        target, drafts, failed = self._place(folder, folder=True), self._draft_folder(), {}
        copies: list[tuple[str, Path]] = []
        try:
            for local in paths:
                draft = drafts / secrets.token_hex(8)
                copies.append((local.name, draft))
                try:
                    self._copy_in(local, draft)
                except (TargetProblem, NotFoundError):
                    raise
                except CloudError as exc:
                    failed[local.name] = str(exc)
            for name, draft in copies:
                if name in failed:
                    continue
                try:
                    with self._on_disk():
                        with draft.open("rb") as fh:
                            os.fsync(fh.fileno())
                        self._rename(draft, target / name)
                except TargetProblem:
                    raise
                except CloudError as exc:
                    failed[name] = str(exc)
            with self._on_disk():
                _sync_folder(target)
        finally:
            for _, draft in copies:
                with suppress(OSError):
                    draft.unlink()
        self._still_there()
        return failed

    def _copy_in(self, local: Path, draft: Path) -> None:
        try:
            source = local.open("rb")
        except OSError as exc:
            raise CloudError(f"auf dem NAS nicht lesbar: {exc.strerror}")
        with source:
            before = os.fstat(source.fileno())
            if before.st_size > self.room():
                self._broken = TargetProblem(f"Auf der Platte „{self._name}“ ist kein Platz mehr.")
                raise self._broken
            with self._on_disk(), draft.open("xb") as copy:
                self._still_there()  # erst jetzt ist sicher, wohin geschrieben wird
                for block in self._read_nas(source):
                    self.check_cancelled()
                    copy.write(block)
            with self._on_disk():
                os.utime(draft, ns=(before.st_mtime_ns, before.st_mtime_ns))
                written = draft.stat().st_size
        try:
            after = local.stat()
        except OSError:
            after = None
        if not after or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns) or written != before.st_size:
            raise CloudError("Die Datei hat sich beim Kopieren geändert")

    @staticmethod
    def _read_nas(source: BinaryIO) -> Iterator[bytes]:
        try:
            yield from _blocks(source)
        except OSError as exc:
            raise CloudError(f"auf dem NAS nicht lesbar: {exc.strerror}")

    def _rename(self, source: Path, target: Path) -> None:
        if os.path.lexists(target):
            raise CloudError(f"Auf der Platte liegt schon etwas mit diesem Namen: {target.name}")
        self._still_there()
        os.rename(source, target)

    def uploaded_mark(self, path: str, size: int, sha1: str) -> str:
        raise CloudError("Einen Sync auf eine Platte gibt es nicht.")

    # --- Alte Versionen

    def move(self, path: str, folder: str) -> None:
        self.ensure_folder(folder)
        source, target = self._place(path), self._place(folder, folder=True)
        with self._on_disk():
            self._rename(source, target / source.name)
        # Verschoben ist sie jetzt. Scheitert das Sichern danach, soll die Version trotzdem in die Liste; der Lauf endet beim nächsten Schritt.
        with suppress(TargetProblem, CloudError), self._on_disk():
            _sync_folder(target)
            _sync_folder(source.parent)

    def archive_many(self, items: dict[str, str], folder: str) -> dict[str, str]:
        failed = {}
        for uid, path in items.items():
            try:
                self.move(path, folder)
            except CloudError as exc:  # auch wenn die Platte streikt: Was schon umgezogen ist, muss der Aufrufer erfahren
                failed[uid] = str(exc)
        return failed

    def trash(self, path: str) -> None:
        """Löscht einen Ordner mit alten Versionen endgültig, sonst nichts."""
        place, parts = self._place(path, folder=True), path.strip("/").split("/")
        if len(parts) < 4 or parts[1] not in VERSIONS:
            raise CloudError(f"Hier löscht Backup Hub nichts: {path}")
        with self._on_disk():
            shutil.rmtree(place)

    def trash_many(self, items: dict[str, str]) -> dict[str, str]:
        raise CloudError("Einen Papierkorb gibt es auf der Platte nicht.")

    # --- Zurückholen

    def download_many(self, paths: list[str], folder: Path) -> None:
        for path in paths:
            place = self._place(path)
            with self._on_disk():
                if place.is_symlink():
                    raise NotFoundError("Auf der Platte nicht gefunden")
                source = place.open("rb")
            with source, (folder / place.name).open("xb") as copy:
                blocks = _blocks(source)
                while True:
                    with self._on_disk():
                        block = next(blocks, b"")
                    if not block:
                        break
                    self.check_cancelled()
                    copy.write(block)
        self._still_there()
