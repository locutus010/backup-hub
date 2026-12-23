from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from protonback.config import Config, Source
from protonback.db import Database
from protonback.diff import ARCHIVE_FORMAT, FileStat, archive_dir, compute_diff, scan_source
from protonback.proton import (AuthError, NotFoundError, ProtonClient, ProtonError, UnsupportedNameError,
                               literal_path)

RETRIES = 3
RETRY_SLEEP = 2.0
BATCH_FILES = 50
BATCH_BYTES = 256 * 1024 * 1024


@dataclass
class Progress:
    total: int
    done: int
    current: str


@dataclass
class RunResult:
    status: str = "ok"
    message: str = ""
    new: int = 0
    changed: int = 0
    deleted: int = 0
    failed: int = 0


def _check_sources(cfg: Config) -> str | None:
    for src in cfg.sources:
        if not os.path.isdir(src.local_path):
            return f"Quelle fehlt: {src.local_path}"
        if src.require_mount and not os.path.ismount(src.local_path):
            return f"Mount fehlt: {src.local_path}"
    return None


def _preflight(cfg: Config, client: ProtonClient) -> str | None:
    problem = _check_sources(cfg)
    if problem:
        return problem
    try:
        if not client.check_session():
            return "Proton-Anmeldung abgelaufen — bitte neu anmelden."
    except ProtonError as exc:
        return f"Proton nicht erreichbar: {exc}"
    return None


def _printable(text: str) -> str:
    """Macht Dateinamen anzeigbar, die kein gültiges UTF-8 sind."""
    return text.encode("utf-8", "backslashreplace").decode()


def remote_path(root: str, src: Source, relpath: str) -> str:
    return "/".join([root.rstrip("/"), src.remote_path.strip("/"), relpath])


def index_key(cfg: Config, src: Source) -> str:
    """Der Index gilt für ein Cloud-Ziel: Ein neuer Cloud-Pfad bekommt eine vollständige Sicherung."""
    return remote_path(cfg.remote_root, src, "").rstrip("/")


@dataclass
class _Upload:
    src: Source
    kind: str  # "new" oder "changed", zugleich der Zähler in RunResult
    relpath: str
    stat: FileStat

    @property
    def local(self) -> Path:
        return Path(self.src.local_path) / self.relpath


def _name_problem(up: _Upload) -> str | None:
    try:
        up.relpath.encode()
        literal_path(up.local)
    except UnicodeEncodeError:
        return "Dateiname ist kein gültiges UTF-8"
    except UnsupportedNameError as exc:
        return str(exc)
    return None


def _groups(uploads: list[_Upload]) -> list[list[_Upload]]:
    """Fasst Dateien desselben Ordners zusammen, begrenzt nach Anzahl und Größe."""
    folders: dict[tuple[str, Path], list[_Upload]] = {}
    for up in uploads:
        folders.setdefault((up.src.name, up.local.parent), []).append(up)
    result = []
    for files in folders.values():
        group, size = [], 0
        for up in files:
            if group and (len(group) >= BATCH_FILES or size + up.stat.size > BATCH_BYTES):
                result.append(group)
                group, size = [], 0
            group.append(up)
            size += up.stat.size
        result.append(group)
    return result


def run_backup(cfg: Config, db: Database, client: ProtonClient, log: logging.Logger,
               on_progress: Callable[[Progress], None] | None = None,
               now: datetime | None = None) -> RunResult:
    now = now or datetime.now()
    problem = _preflight(cfg, client)
    if problem:
        return RunResult("failed", problem)

    deletions: list[tuple[Source, str]] = []
    uploads: list[_Upload] = []
    for src in cfg.sources:
        try:
            local = scan_source(Path(src.local_path))
        except OSError as exc:
            return RunResult("failed", f"Quelle nicht lesbar: {exc}")
        indexed = db.entries(index_key(cfg, src))
        if indexed and not local:
            return RunResult("failed", f"Quelle ist leer, Abbruch zur Sicherheit: {src.local_path}")
        d = compute_diff(local, indexed)
        deletions += [(src, rp) for rp in d.deleted]
        uploads += [_Upload(src, "new", rp, local[rp]) for rp in d.new]
        uploads += [_Upload(src, "changed", rp, local[rp]) for rp in d.changed]
    problem = _check_sources(cfg)
    if problem:
        return RunResult("failed", problem)

    result = RunResult()
    total, done = len(deletions) + len(uploads), 0
    archive_root = archive_dir(cfg.archive_root, now)
    log.info("Lauf startet: %d Aufgabe(n)", total)

    def progress(current: str) -> None:
        if on_progress:
            on_progress(Progress(total, done, _printable(current)))

    def failed(target: str, exc: ProtonError) -> bool:
        """Zählt den Fehler. True, wenn der ganze Lauf enden muss."""
        log.error("Fehlgeschlagen: %s (%s)", target, exc)
        result.failed += 1
        # Liegt es an Netz, Anmeldung oder NAS, würden auch alle weiteren Dateien scheitern.
        problem = _preflight(cfg, client)
        if problem:
            result.status, result.message = "failed", problem
        return problem is not None

    def uploaded(up: _Upload) -> None:
        db.upsert_file(index_key(cfg, up.src), up.relpath, up.stat)
        setattr(result, up.kind, getattr(result, up.kind) + 1)
        log.info("Hochgeladen (%s): %s", up.kind, remote_path(cfg.remote_root, up.src, up.relpath))

    for src, rp in deletions:
        progress(f"{src.name}/{rp}")
        target = remote_path(cfg.remote_root, src, rp)
        try:
            _archive(client, target, remote_path(archive_root, src, rp).rsplit("/", 1)[0], log)
            db.remove_file(index_key(cfg, src), rp)
            result.deleted += 1
            log.info("Archiviert: %s", target)
        except ProtonError as exc:
            if failed(target, exc):
                return result
        done += 1

    possible = []
    for up in uploads:
        reason = _name_problem(up)
        if reason:
            log.error("Übersprungen: %s (%s)", _printable(up.relpath), _printable(reason))
            result.failed += 1
            done += 1
        else:
            possible.append(up)

    for group in _groups(possible):
        first = group[0]
        more = f" und {len(group) - 1} weitere" if len(group) > 1 else ""
        progress(f"{first.src.name}/{first.relpath}{more}")
        remote_dir = remote_path(cfg.remote_root, first.src, first.relpath).rsplit("/", 1)[0]
        for up in _upload_group(client, group, remote_dir, uploaded, log):
            try:
                _upload(client, up.local, remote_dir, log)
                uploaded(up)
            except ProtonError as exc:
                if failed(remote_path(cfg.remote_root, up.src, up.relpath), exc):
                    return result
        done += len(group)
    progress("")

    _cleanup_archive(cfg, client, now, log)
    if result.failed:
        result.status = "ok_with_errors"
        result.message = f"{result.failed} Datei(en) fehlgeschlagen — nächster Lauf versucht es erneut."
    return result


def _upload_group(client: ProtonClient, group: list[_Upload], remote_dir: str,
                  uploaded: Callable[[_Upload], None], log: logging.Logger) -> list[_Upload]:
    """Lädt die Gruppe in einem Aufruf hoch und liefert, was noch einzeln versucht werden muss."""
    if len(group) == 1:
        return group
    try:
        client.ensure_folder(remote_dir)
        failures = client.upload_many([up.local for up in group], remote_dir)
    except ProtonError as exc:
        log.warning("Gruppe in %s fehlgeschlagen, versuche es einzeln: %s", remote_dir, exc)
        return group
    for up in group:
        if up.local.name not in failures:
            uploaded(up)
    return [up for up in group if up.local.name in failures]


def _retry(fn: Callable[[], None], log: logging.Logger, what: str) -> None:
    for attempt in range(1, RETRIES + 1):
        try:
            return fn()
        except (AuthError, NotFoundError, UnsupportedNameError):
            raise
        except ProtonError as exc:
            log.warning("Versuch %d/%d für %s fehlgeschlagen: %s", attempt, RETRIES, what, exc)
            if attempt == RETRIES:
                raise
            time.sleep(RETRY_SLEEP * attempt)


def _upload(client: ProtonClient, local: Path, remote_dir: str, log: logging.Logger) -> None:
    def step() -> None:
        client.ensure_folder(remote_dir)
        client.upload(local, remote_dir)

    _retry(step, log, str(local))


def _archive(client: ProtonClient, remote_file: str, target_dir: str, log: logging.Logger) -> None:
    if not client.exists(remote_file):
        log.warning("In der Cloud schon nicht mehr vorhanden: %s", remote_file)
        return

    def step() -> None:
        client.ensure_folder(target_dir)
        client.move(remote_file, target_dir)

    _retry(step, log, remote_file)


def _cleanup_archive(cfg: Config, client: ProtonClient, now: datetime, log: logging.Logger) -> None:
    if cfg.archive_keep_days == 0:
        return
    cutoff = now - timedelta(days=cfg.archive_keep_days)
    try:
        for entry in client.list(cfg.archive_root):
            try:
                moment = datetime.strptime(entry.name, ARCHIVE_FORMAT)
            except ValueError:
                continue
            if entry.is_dir and moment < cutoff:
                client.trash(entry.path)
                log.info("Altes Archiv in den Papierkorb verschoben: %s", entry.path)
    except NotFoundError:
        pass
    except ProtonError as exc:
        log.warning("Archiv-Aufräumen übersprungen: %s", exc)
