from __future__ import annotations

import fcntl
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from protonback.diff import FileStat

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    source TEXT NOT NULL,
    relpath TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL,
    PRIMARY KEY (source, relpath)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    new_count INTEGER NOT NULL DEFAULT 0,
    changed_count INTEGER NOT NULL DEFAULT 0,
    deleted_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'backup'
);
CREATE TABLE IF NOT EXISTS sync_files (
    pair TEXT NOT NULL,
    relpath TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    sha1 TEXT NOT NULL,
    remote_mark TEXT NOT NULL,
    PRIMARY KEY (pair, relpath)
);
CREATE TABLE IF NOT EXISTS sync_folders (
    pair TEXT NOT NULL,
    relpath TEXT NOT NULL,
    PRIMARY KEY (pair, relpath)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class SyncState:
    """Stand einer Datei beim letzten gelungenen Abgleich."""

    size: int
    mtime_ns: int
    sha1: str
    remote_mark: str


@dataclass
class RunRow:
    id: int
    started_at: str
    finished_at: str | None
    status: str
    new_count: int
    changed_count: int
    deleted_count: int
    failed_count: int
    message: str
    log_path: str
    mode: str = "backup"


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: TUI-Worker-Thread schreibt, Run-Lock serialisiert Läufe
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        if "mode" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(runs)")}:
            self.conn.execute("ALTER TABLE runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'backup'")

    def _write(self, sql: str, values: tuple) -> sqlite3.Cursor:
        with self.conn:
            return self.conn.execute(sql, values)

    def sync_entries(self, pair: str) -> dict[str, SyncState]:
        rows = self.conn.execute(
            "SELECT relpath, size, mtime_ns, sha1, remote_mark FROM sync_files WHERE pair = ?", (pair,))
        return {r["relpath"]: SyncState(r["size"], r["mtime_ns"], r["sha1"], r["remote_mark"]) for r in rows}

    def sync_put(self, pair: str, relpath: str, state: SyncState) -> None:
        self._write("INSERT OR REPLACE INTO sync_files (pair, relpath, size, mtime_ns, sha1, remote_mark)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (pair, relpath, state.size, state.mtime_ns, state.sha1, state.remote_mark))

    def sync_drop(self, pair: str, relpath: str) -> None:
        self._write("DELETE FROM sync_files WHERE pair = ? AND relpath = ?", (pair, relpath))

    def sync_folders(self, pair: str) -> set[str]:
        return {r["relpath"] for r in self.conn.execute("SELECT relpath FROM sync_folders WHERE pair = ?", (pair,))}

    def sync_put_folder(self, pair: str, relpath: str) -> None:
        self._write("INSERT OR IGNORE INTO sync_folders (pair, relpath) VALUES (?, ?)", (pair, relpath))

    def sync_drop_folder(self, pair: str, relpath: str) -> None:
        self._write("DELETE FROM sync_folders WHERE pair = ? AND relpath = ?", (pair, relpath))

    def entries(self, source: str) -> dict[str, FileStat]:
        rows = self.conn.execute(
            "SELECT relpath, size, mtime_ns FROM files WHERE source = ?", (source,)
        )
        return {r["relpath"]: FileStat(r["size"], r["mtime_ns"]) for r in rows}

    def upsert_file(self, source: str, relpath: str, stat: FileStat) -> None:
        self.conn.execute(
            "INSERT INTO files (source, relpath, size, mtime_ns, uploaded_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(source, relpath) DO UPDATE SET size=excluded.size,"
            " mtime_ns=excluded.mtime_ns, uploaded_at=excluded.uploaded_at",
            (source, relpath, stat.size, stat.mtime_ns, _now()),
        )
        self.conn.commit()

    def remove_file(self, source: str, relpath: str) -> None:
        self.conn.execute(
            "DELETE FROM files WHERE source = ? AND relpath = ?", (source, relpath)
        )
        self.conn.commit()

    def start_run(self, log_path: str, mode: str = "backup") -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, status, log_path, mode) VALUES (?, 'running', ?, ?)",
            (_now(), log_path, mode),
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(
        self,
        run_id: int,
        status: str,
        *,
        new: int = 0,
        changed: int = 0,
        deleted: int = 0,
        failed: int = 0,
        message: str = "",
    ) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, status=?, new_count=?, changed_count=?,"
            " deleted_count=?, failed_count=?, message=? WHERE id=?",
            (_now(), status, new, changed, deleted, failed, message, run_id),
        )
        self.conn.commit()

    def abort_stale_runs(self, mode: str = "backup") -> int:
        cur = self.conn.execute(
            "UPDATE runs SET finished_at=?, status='aborted', message='Lauf wurde abgebrochen.'"
            " WHERE status='running' AND mode=?", (_now(), mode))
        self.conn.commit()
        return cur.rowcount

    def last_runs(self, limit: int = 20, mode: str | None = None) -> list[RunRow]:
        rows = self.conn.execute(
            "SELECT * FROM runs WHERE ? IS NULL OR mode = ? ORDER BY id DESC LIMIT ?", (mode, mode, limit)
        )
        return [RunRow(**dict(r)) for r in rows]


class AlreadyRunning(RuntimeError):
    pass


class RunLock:
    """Exklusiver Datei-Lock, verhindert parallele Läufe derselben Art."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "w")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._fh.close()
            self._fh = None
            raise AlreadyRunning("Ein Lauf dieser Art ist bereits aktiv.")
        except OSError:
            self._fh.close()
            self._fh = None
            raise
        return self

    def __exit__(self, *exc) -> None:
        if self._fh is not None:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None
