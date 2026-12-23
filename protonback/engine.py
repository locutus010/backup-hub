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
from protonback.diff import ARCHIVE_FORMAT, archive_dir, compute_diff, scan_source
from protonback.proton import AuthError, NotFoundError, ProtonClient, ProtonError, UnsupportedNameError

RETRIES = 3
RETRY_SLEEP = 2.0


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


def run_backup(cfg: Config, db: Database, client: ProtonClient, log: logging.Logger,
               on_progress: Callable[[Progress], None] | None = None,
               now: datetime | None = None) -> RunResult:
    now = now or datetime.now()
    problem = _preflight(cfg, client)
    if problem:
        return RunResult("failed", problem)

    deletions, uploads, scans = [], [], {}
    for src in cfg.sources:
        try:
            local = scan_source(Path(src.local_path))
        except OSError as exc:
            return RunResult("failed", f"Quelle nicht lesbar: {exc}")
        indexed = db.entries(index_key(cfg, src))
        if indexed and not local:
            return RunResult("failed", f"Quelle ist leer, Abbruch zur Sicherheit: {src.local_path}")
        scans[src.name] = local
        d = compute_diff(local, indexed)
        deletions += [(src, "deleted", rp) for rp in d.deleted]
        uploads += [(src, "new", rp) for rp in d.new] + [(src, "changed", rp) for rp in d.changed]
    problem = _check_sources(cfg)
    if problem:
        return RunResult("failed", problem)

    result = RunResult()
    work = deletions + uploads
    archive_root = archive_dir(cfg.archive_root, now)
    log.info("Lauf startet: %d Aufgabe(n)", len(work))
    for done, (src, kind, rp) in enumerate(work):
        if on_progress:
            on_progress(Progress(len(work), done, _printable(f"{src.name}/{rp}")))
        target = remote_path(cfg.remote_root, src, rp)
        try:
            rp.encode()
        except UnicodeEncodeError:
            log.error("Übersprungen, Dateiname ist kein gültiges UTF-8: %s", _printable(rp))
            result.failed += 1
            continue
        try:
            if kind == "deleted":
                _archive(client, target, remote_path(archive_root, src, rp).rsplit("/", 1)[0], log)
                db.remove_file(index_key(cfg, src), rp)
                log.info("Archiviert: %s", target)
            else:
                _upload(client, Path(src.local_path) / rp, target.rsplit("/", 1)[0], log)
                db.upsert_file(index_key(cfg, src), rp, scans[src.name][rp])
                log.info("Hochgeladen (%s): %s", kind, target)
            setattr(result, kind, getattr(result, kind) + 1)
        except ProtonError as exc:
            log.error("Fehlgeschlagen: %s (%s)", target, exc)
            result.failed += 1
            # Liegt es an Netz, Anmeldung oder NAS, würden auch alle weiteren Dateien scheitern.
            problem = _preflight(cfg, client)
            if problem:
                result.status, result.message = "failed", problem
                return result
    if on_progress:
        on_progress(Progress(len(work), len(work), ""))

    _cleanup_archive(cfg, client, now, log)
    if result.failed:
        result.status = "ok_with_errors"
        result.message = f"{result.failed} Datei(en) fehlgeschlagen — nächster Lauf versucht es erneut."
    return result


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
