"""Lädt die Foto-Zeitleiste einer Cloud aufs NAS. Dort kommt nur etwas dazu, in der Cloud ändert sich nie etwas."""
from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator

from backup_hub import engine
from backup_hub.cloud import Cancelled, CloudError, Photo, Photos
from backup_hub.config import Config, PhotoJob
from backup_hub.db import Database, PhotoState
from backup_hub.diff import WORK_DIR, file_sha1
from backup_hub.engine import Progress, RunResult

LOOKUPS = 4  # so viele Einzelabfragen gleichzeitig
NAME_BYTES = 200  # Platz für „ (2)“ und die Endung, Dateisysteme erlauben 255
READ_ONLY = "Der Foto-Ordner ist nur lesbar. Im Stack darf hinter ihm kein „:ro“ stehen, und Backup Hub braucht dort Schreibrecht."
FULL = "Der Foto-Ordner ist voll."


class _Stop(Exception):
    """Der ganze Lauf endet; der Text wird zur Meldung."""


@dataclass
class _Item:
    photo: Photo
    relpath: str  # vorgesehener Platz


def local_name(name: str) -> str:
    """So heißt die Datei auf dem NAS, lesbar auch über eine Netzwerkfreigabe."""
    path = PurePosixPath(re.sub(r'["\\:?<>|*/\x00-\x1f]', "_", unicodedata.normalize("NFC", name)).rstrip(" .") or "Unbenannt")
    stem = path.stem.encode()[:NAME_BYTES].decode(errors="ignore")
    return f"{stem}{path.suffix[:20]}"


def _fold(relpath: str) -> str:
    """Gleich für alle Schreibweisen, die Windows und manche Dateisysteme nicht unterscheiden."""
    return unicodedata.normalize("NFC", relpath).casefold()


def _device(path: Path) -> int:
    return path.stat().st_dev


def run_photos(job: PhotoJob, db: Database, library: Photos, log: logging.Logger, *,
               on_progress: Callable[[Progress], None] | None = None, dry_run: bool = False) -> RunResult:
    run = _Run(job, db, library, log, on_progress)
    try:
        run.check(engine._connect(run.folders, library, log, on_progress))
        items = run.plan(remember=not dry_run)
        if dry_run:
            run.result.planned = [("laden", item.relpath) for item in items]
            for action, relpath in run.result.planned:
                log.info("%s: %s", action, relpath)
            run.result.message = f"Probelauf: {len(items)} Foto(s) zu laden, nichts geändert."
        else:
            run.execute(items)
    except Cancelled:
        run.result.status, run.result.message = "stopped", "Angehalten."
    except _Stop as exc:
        run.result.status, run.result.message = "failed", str(exc)
    if run.result.status == "ok" and run.result.failed:
        run.result.status = "ok_with_errors"
        run.result.message = f"{run.result.failed} Foto(s) fehlgeschlagen — nächster Lauf versucht es erneut."
    return run.result


class _Run:
    def __init__(self, job: PhotoJob, db: Database, library: Photos, log: logging.Logger,
                 on_progress: Callable[[Progress], None] | None):
        self.job, self.db, self.library, self.log, self.on_progress = job, db, library, log, on_progress
        self.root = Path(job.local_path)
        self.folders = Config(sources=[job])  # in der Form, die der Preflight des Backups erwartet
        self.result = RunResult()
        self.total = self.done = self.device = 0
        self.kept: set[str] = set()  # Kennungen, die dieser Lauf geladen hat
        self.owner: dict[str, str] = {}  # Platz auf dem NAS -> Kennung des Fotos, dem er gehört

    # --- Prüfen

    def check(self, problem: str | None) -> None:
        if problem:
            raise _Stop(problem)
        if not os.access(self.root, os.W_OK | os.X_OK):
            raise _Stop(READ_ONLY)

    def fail(self, what: str, reason: Exception, size: int = 0) -> None:
        code = getattr(reason, "errno", None)
        self.log.error("Fehlgeschlagen: %s (%s)", engine._printable(what), reason)
        self.result.failed += 1
        if code == errno.EROFS:
            raise _Stop(READ_ONLY)
        if code in (errno.ENOSPC, errno.EDQUOT):
            raise _Stop(FULL)
        self.check(engine._preflight(self.folders, self.library))  # Netz, Anmeldung oder NAS weg: nicht jedes weitere versuchen
        if shutil.disk_usage(self.root).free < size:
            raise _Stop(FULL)

    def progress(self, current: str = "") -> None:
        if self.on_progress:
            self.on_progress(Progress(self.total, self.done, engine._printable(current)))

    def _still_mounted(self) -> None:
        """Sonst landete das Foto im leeren Einhängepunkt."""
        if _device(self.root) != self.device:
            raise _Stop(f"Der Foto-Ordner wurde während des Laufs ausgehängt: {self.root}")

    # --- Planen

    def plan(self, remember: bool) -> list[_Item]:
        """Was noch zu laden ist und wohin. Was schon daliegt, wird nur vermerkt."""
        self.device = _device(self.root)
        self.progress("Liste der Fotos wird gelesen …")
        try:
            photos = sorted(self.library.timeline(), key=lambda p: (p.taken, p.uid))
        except CloudError as exc:
            self.log.error("%s", exc)
            raise _Stop(f"Die Foto-Liste ließ sich nicht laden: {exc}")
        known, shown = self.db.photos(self.job.id), {p.uid for p in photos}
        partners = {uid: p for p in photos for uid in p.related if uid not in shown}
        self.owner = {_fold(state.relpath): uid for uid, state in known.items() if uid in shown or uid in partners}
        places = {uid: state.relpath for uid, state in known.items()}
        items = []

        def add(photo: Photo, folder: str, name: str) -> None:
            self.library.check_cancelled()
            relpath, present = self._place(photo, folder, name)
            places[photo.uid] = relpath
            self.owner[_fold(relpath)] = photo.uid
            if not present:
                items.append(_Item(photo, relpath))
            elif remember:
                self.db.put_photo(self.job.id, photo.uid, PhotoState(relpath, photo.size, photo.sha1))
                self.log.info("Schon da: %s", relpath)

        for photo in photos:
            folder, name = f"{datetime.fromtimestamp(photo.taken):%Y/%Y-%m}", local_name(photo.name)
            places.setdefault(photo.uid, f"{folder}/{name}")
            try:
                if not self._is_there(known.get(photo.uid), photo.sha1):
                    add(photo, folder, name)
            except OSError as exc:
                self.fail(places[photo.uid], exc)
        missing = [uid for uid in partners if not self._is_there(known.get(uid))]
        for uid, partner in zip(missing, self._look_up(missing)):
            main, place = partners[uid], PurePosixPath(places[partners[uid].uid])
            if isinstance(partner, CloudError):
                self.fail(f"Video zu {place}", partner)
                continue
            name = PurePosixPath(local_name(partner.name))
            if _fold(name.stem) == _fold(PurePosixPath(local_name(main.name)).stem):
                name = PurePosixPath(place.stem + name.suffix)  # „IMG_1 (2).MOV“ gehört zu „IMG_1 (2).HEIC“
            try:
                add(partner, str(place.parent), str(name))
            except OSError as exc:
                self.fail(f"Video zu {place}", exc)
        return sorted(items, key=lambda item: (item.photo.taken, item.relpath))

    def _look_up(self, uids: list[str]) -> list[Photo | CloudError]:
        def one(uid: str) -> Photo | CloudError:
            try:
                return self.library.photo(uid)
            except CloudError as exc:
                return exc

        with ThreadPoolExecutor(LOOKUPS) as pool:
            return [*pool.map(one, uids)]

    def _is_there(self, state: PhotoState | None, sha1: str = "") -> bool:
        if not state or (sha1 and state.sha1 and sha1 != state.sha1):
            return False
        try:
            st = (self.root / state.relpath).lstat()
        except OSError:
            return False  # ob der Platz frei oder nur nicht lesbar ist, klärt _place
        return stat.S_ISREG(st.st_mode) and st.st_size == state.size

    def _place(self, photo: Photo, folder: str, name: str) -> tuple[str, bool]:
        """Der erste freie Platz, oder der, an dem genau dieses Foto schon liegt."""
        path = PurePosixPath(name)
        for number in count(1):
            relpath = f"{folder}/{path.stem} ({number}){path.suffix}" if number > 1 else f"{folder}/{name}"
            if self.owner.get(_fold(relpath), photo.uid) != photo.uid:
                continue
            target = self.root / relpath
            try:
                st = target.lstat()
            except (FileNotFoundError, NotADirectoryError):  # jeder andere Fehler sagt nicht, dass dort nichts liegt
                return relpath, False
            if photo.sha1 and stat.S_ISREG(st.st_mode) and st.st_size == photo.size and file_sha1(target) == photo.sha1:
                return relpath, True

    # --- Laden

    def execute(self, items: list[_Item]) -> None:
        self.total = len(items)
        self.log.info("Fotos: %d zu laden", self.total)
        need, free = sum(item.photo.size for item in items), shutil.disk_usage(self.root).free
        if need > free:
            raise _Stop(f"Der Platz im Foto-Ordner reicht nicht: Gebraucht werden {engine._amount(need)}, frei ist noch {engine._amount(free)}.")
        work = self.root / WORK_DIR
        if work.is_symlink():
            raise _Stop(f"{work} darf kein Symlink sein.")
        self.tmp = work / "tmp"
        shutil.rmtree(self.tmp, ignore_errors=True)  # Reste eines abgebrochenen Laufs
        try:
            for group in _groups(items):
                more = f" und {len(group) - 1} weitere" if len(group) > 1 else ""
                self.progress(f"{group[0].relpath}{more}")
                self._load(group)
                self.done += len(group)
            self.progress()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
            try:
                work.rmdir()  # nur wenn leer
            except OSError:
                pass

    def _staging(self) -> tempfile.TemporaryDirectory:
        self._still_mounted()
        self.tmp.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=self.tmp)

    def _load(self, group: list[_Item]) -> None:
        rest = group
        if len(group) > 1:
            try:
                rest = self._attempt(group)
            except (CloudError, OSError) as exc:
                self.log.warning("Gruppe fehlgeschlagen, versuche es einzeln: %s", exc)
                rest = [item for item in group if item.photo.uid not in self.kept]
        for item in rest:
            def step() -> None:
                if self._attempt([item]):
                    raise CloudError("Prüfsumme oder Größe des Downloads stimmt nicht")

            try:
                engine._retry(step, self.log, item.relpath)
            except (CloudError, OSError) as exc:
                self.fail(item.relpath, exc, item.photo.size)

    def _attempt(self, group: list[_Item]) -> list[_Item]:
        """Lädt gemeinsam und liefert, was nicht oder nicht richtig ankam."""
        rest = []
        with self._staging() as folder:
            files = self.library.fetch([item.photo for item in group], Path(folder))
            for item in group:
                file = files.get(item.photo.uid)
                if file and self._intact(file, item.photo):
                    self._keep(file, item)
                else:
                    rest.append(item)
        return rest

    @staticmethod
    def _intact(file: Path, photo: Photo) -> bool:
        return file.stat().st_size == photo.size and (not photo.sha1 or file_sha1(file) == photo.sha1)

    def _keep(self, file: Path, item: _Item) -> None:
        photo, wanted = item.photo, PurePosixPath(item.relpath)
        try:
            os.utime(file, (photo.taken, photo.taken))
        except OSError:
            pass  # manche Dateisysteme kennen keine Zeiten vor 1970 oder 1980
        # Seit dem Planen kann dort etwas anderes angelegt worden sein.
        relpath, present = self._place(photo, str(wanted.parent), wanted.name)
        target = self.root / relpath
        self._still_mounted()
        if not present:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(file, target)
            self._still_mounted()
        self.owner[_fold(relpath)] = photo.uid
        self.db.put_photo(self.job.id, photo.uid, PhotoState(relpath, photo.size, photo.sha1))
        self.kept.add(photo.uid)
        self.result.new += 1
        self.log.info("Geladen: %s", relpath)


def _groups(items: list[_Item]) -> Iterator[list[_Item]]:
    group, size = [], 0
    for item in items:
        if group and (len(group) >= engine.BATCH_FILES or size + item.photo.size > engine.BATCH_BYTES):
            yield group
            group, size = [], 0
        group.append(item)
        size += item.photo.size
    if group:
        yield group
