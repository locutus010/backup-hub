from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

from protonback import config
from protonback.config import Config
from protonback.db import Database, RunLock
from protonback.engine import Progress, RunResult, run_backup
from protonback.proton import ProtonClient


def execute_run(cfg: Config, db: Database, client: ProtonClient, *, console: bool = False,
                on_start: Callable[[Path], None] | None = None,
                on_progress: Callable[[Progress], None] | None = None) -> RunResult:
    state = config.state_dir()
    with RunLock(state / "run.lock"):
        db.abort_stale_runs()
        log_path = state / "logs" / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = logging.Logger("protonback", logging.INFO)
        handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
        if console:
            handlers.append(logging.StreamHandler(sys.stderr))
        for handler in handlers:
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(handler)
        run_id = db.start_run(str(log_path))
        try:
            if on_start:
                on_start(log_path)
            result = run_backup(cfg, db, client, log, on_progress=on_progress)
        except Exception as exc:
            log.exception("Unerwarteter Fehler")
            result = RunResult("failed", f"Unerwarteter Fehler: {exc}")
        log.info("Lauf beendet: %s — %d neu, %d geändert, %d gelöscht, %d fehlgeschlagen. %s",
                 result.status, result.new, result.changed, result.deleted, result.failed, result.message)
        db.finish_run(run_id, result.status, new=result.new, changed=result.changed,
                      deleted=result.deleted, failed=result.failed, message=result.message)
        for handler in handlers:
            handler.close()
        return result
