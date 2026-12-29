from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from backup_hub import config
from backup_hub.cloud import Access
from backup_hub.config import Config, Job, kind
from backup_hub.db import Database, RunLock
from backup_hub.engine import Progress, RunResult, run_backup
from backup_hub.photos import run_photos
from backup_hub.syncer import SyncResult, run_sync

LOG_DAYS = 30
LOCKS = {"backup": "run.lock", "sync": "sync.lock", "photos": "photos.lock"}
LOGS = {"backup": "run", "sync": "sync", "photos": "photos"}
Result = RunResult | SyncResult


def execute_job(cfg: Config, job: Job, db: Database, client: Access, *, console: bool = False,
                dry_run: bool = False, force: bool = False, approved: set[tuple[str, str]] | None = None,
                on_start: Callable[[int], None] | None = None,
                on_progress: Callable[[Progress], None] | None = None) -> Result:
    """Führt einen Job aus. on_start erhält die Laufnummer; ein Probelauf hat keine und hinterlässt kein Log."""
    cfg, mode = cfg.only(job), kind(job)

    def work(log: logging.Logger) -> Result:
        if mode == "backup":
            return run_backup(cfg, db, client, log, on_progress=on_progress, dry_run=dry_run)
        if mode == "photos":
            return run_photos(job, db, client, log, on_progress=on_progress, dry_run=dry_run)
        return run_sync(cfg, db, client, log, on_progress=on_progress, dry_run=dry_run, force=force, approved=approved)

    with RunLock(config.state_dir() / LOCKS[mode]):
        if dry_run:
            # Ein Probelauf hat kein eigenes Log. In der Oberfläche landen seine Fehler im Log des Containers.
            log = _logger([logging.StreamHandler(sys.stderr)], logging.INFO if console else logging.WARNING)
            result = work(log)
            if result.status == "failed":
                log.error("%s: %s", job.name, result.message)
            else:
                log.info("%s", result.message)
            return result
        db.abort_stale_runs(mode)
        logs = config.state_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        _remove_old_logs(logs)
        log_path = logs / f"{LOGS[mode]}-{datetime.now():%Y%m%d-%H%M%S}-{job.id}.log"
        handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
        if console:
            handlers.append(logging.StreamHandler(sys.stderr))
        log = _logger(handlers)
        run_id = db.start_run(str(log_path), mode, job.id)
        try:
            if on_start:
                on_start(run_id)
            result = work(log)
        except Exception as exc:
            log.exception("Unerwarteter Fehler")
            text = f"Unerwarteter Fehler: {exc}"
            result = SyncResult("failed", text) if mode == "sync" else RunResult("failed", text)
        _finish(db, run_id, result, log)
        for handler in handlers:
            handler.close()
        return result


def _finish(db: Database, run_id: int, r: Result, log: logging.Logger) -> None:
    if isinstance(r, RunResult):
        log.info("Lauf beendet: %s — %d neu, %d geändert, %d gelöscht, %d fehlgeschlagen. %s",
                 r.status, r.new, r.changed, r.deleted, r.failed, r.message)
        db.finish_run(run_id, r.status, new=r.new, changed=r.changed, deleted=r.deleted, failed=r.failed,
                      message=r.message)
        return
    log.info("Sync beendet: %s — %d hoch, %d runter, %d in der Cloud gelöscht, %d auf dem NAS gelöscht, "
             "%d Konflikte, %d fehlgeschlagen. %s", r.status, r.uploaded, r.downloaded, r.deleted_remote,
             r.deleted_local, r.conflicts, r.failed, r.message)
    details = {"deletions": r.planned} if r.blocked else {"conflicts": r.conflicts} if r.conflicts else None
    db.finish_run(run_id, r.status, new=r.uploaded, changed=r.downloaded, deleted=r.deleted_local + r.deleted_remote,
                  failed=r.failed, message=r.message, details=json.dumps(details) if details else "")


def _logger(handlers: list[logging.Handler], level: int = logging.INFO) -> logging.Logger:
    log = logging.Logger("backup_hub", level)
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    return log


def _remove_old_logs(logs: Path) -> None:
    limit = time.time() - LOG_DAYS * 86400
    for prefix in LOGS.values():
        for path in logs.glob(f"{prefix}-*.log"):
            if path.stat().st_mtime < limit:
                path.unlink(missing_ok=True)
