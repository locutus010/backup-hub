from __future__ import annotations

import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, TypeVar

from protonback import config
from protonback.config import Config
from protonback.db import Database, RunLock
from protonback.engine import Progress, RunResult, run_backup
from protonback.proton import ProtonClient
from protonback.syncer import SyncResult, run_sync

LOG_DAYS = 30
R = TypeVar("R", RunResult, SyncResult)


def execute_run(cfg: Config, db: Database, client: ProtonClient, *, console: bool = False,
                on_start: Callable[[Path], None] | None = None,
                on_progress: Callable[[Progress], None] | None = None) -> RunResult:
    def work(log: logging.Logger) -> RunResult:
        return run_backup(cfg, db, client, log, on_progress=on_progress)

    def record(run_id: int, r: RunResult, log: logging.Logger) -> None:
        log.info("Lauf beendet: %s — %d neu, %d geändert, %d gelöscht, %d fehlgeschlagen. %s",
                 r.status, r.new, r.changed, r.deleted, r.failed, r.message)
        db.finish_run(run_id, r.status, new=r.new, changed=r.changed, deleted=r.deleted, failed=r.failed,
                      message=r.message)

    with RunLock(config.state_dir() / "run.lock"):
        return _recorded(db, "backup", "run", console, on_start, work, record, RunResult)


def execute_sync(cfg: Config, db: Database, client: ProtonClient, *, console: bool = False,
                 dry_run: bool = False, force: bool = False,
                 on_start: Callable[[Path], None] | None = None,
                 on_progress: Callable[[Progress], None] | None = None) -> SyncResult:
    def work(log: logging.Logger) -> SyncResult:
        return run_sync(cfg, db, client, log, dry_run=dry_run, force=force, on_progress=on_progress)

    def record(run_id: int, r: SyncResult, log: logging.Logger) -> None:
        log.info("Sync beendet: %s — %d hoch, %d runter, %d in der Cloud gelöscht, %d auf dem NAS gelöscht, "
                 "%d Konflikte, %d fehlgeschlagen. %s", r.status, r.uploaded, r.downloaded, r.deleted_remote,
                 r.deleted_local, r.conflicts, r.failed, r.message)
        db.finish_run(run_id, r.status, new=r.uploaded, changed=r.downloaded,
                      deleted=r.deleted_local + r.deleted_remote, failed=r.failed, message=r.message)

    with RunLock(config.state_dir() / "sync.lock"):
        if dry_run:  # ohne Logdatei und Historie, nur Anzeige
            log = _logger([logging.StreamHandler(sys.stderr)])
            result = work(log)
            log.info("%s", result.message)
            return result
        return _recorded(db, "sync", "sync", console, on_start, work, record, SyncResult)


def _logger(handlers: list[logging.Handler]) -> logging.Logger:
    log = logging.Logger("protonback", logging.INFO)
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    return log


def _recorded(db: Database, mode: str, prefix: str, console: bool, on_start: Callable[[Path], None] | None,
              work: Callable[[logging.Logger], R], record: Callable[[int, R, logging.Logger], None],
              failed: type[R]) -> R:
    """Führt einen Lauf mit Logdatei und Eintrag in der Historie aus."""
    db.abort_stale_runs(mode)
    logs = config.state_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    _remove_old_logs(logs)
    log_path = logs / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}.log"
    handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
    if console:
        handlers.append(logging.StreamHandler(sys.stderr))
    log = _logger(handlers)
    run_id = db.start_run(str(log_path), mode)
    try:
        if on_start:
            on_start(log_path)
        result = work(log)
    except Exception as exc:
        log.exception("Unerwarteter Fehler")
        result = failed("failed", f"Unerwarteter Fehler: {exc}")
    record(run_id, result, log)
    for handler in handlers:
        handler.close()
    return result


def _remove_old_logs(logs: Path) -> None:
    limit = time.time() - LOG_DAYS * 86400
    for pattern in ("run-*.log", "sync-*.log"):
        for path in logs.glob(pattern):
            if path.stat().st_mtime < limit:
                path.unlink(missing_ok=True)
