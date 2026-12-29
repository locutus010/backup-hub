from __future__ import annotations

import fcntl
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from backup_hub.config import Folder
from backup_hub.diff import FileStat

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
    mode TEXT NOT NULL DEFAULT 'backup',
    job TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    relpath TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    replaced_at TEXT NOT NULL,
    size INTEGER NOT NULL,
    kind TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    sha1 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS versions_by_path ON versions (job, relpath);
CREATE TABLE IF NOT EXISTS plan_state (
    job TEXT PRIMARY KEY,
    schedule TEXT NOT NULL,
    next_at TEXT,
    retries INTEGER NOT NULL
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
CREATE TABLE IF NOT EXISTS left_folders (
    job TEXT NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (job, name)
);
CREATE TABLE IF NOT EXISTS photos (
    job TEXT NOT NULL,
    uid TEXT NOT NULL,
    relpath TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha1 TEXT NOT NULL,
    PRIMARY KEY (job, uid)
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


@dataclass(frozen=True)
class PhotoState:
    """Wo ein geladenes Foto auf dem NAS liegt."""

    relpath: str
    size: int
    sha1: str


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
    job: str = ""
    details: str = ""


@dataclass(frozen=True)
class Version:
    """Eine alte Fassung im Archiv."""

    id: int
    job: str
    relpath: str
    saved_at: str  # wann diese Fassung gesichert wurde
    replaced_at: str  # wann sie abgelöst wurde
    size: int
    kind: str  # "changed" oder "deleted"
    archive_path: str
    sha1: str = ""


@dataclass(frozen=True)
class PlanState:
    schedule: str  # Zeitplan, zu dem next_at gehört
    next_at: str | None
    retries: int


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: TUI-Worker-Thread schreibt, Run-Lock serialisiert Läufe
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")  # Lesen, während ein Lauf schreibt
        self.conn.executescript(SCHEMA)
        present = {r["name"] for r in self.conn.execute("PRAGMA table_info(runs)")}
        for column, default in (("mode", "backup"), ("job", ""), ("details", "")):
            if column not in present:
                self.conn.execute(f"ALTER TABLE runs ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'")

    def close(self) -> None:
        self.conn.close()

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

    def photos(self, job: str) -> dict[str, PhotoState]:
        rows = self.conn.execute("SELECT uid, relpath, size, sha1 FROM photos WHERE job = ?", (job,))
        return {r["uid"]: PhotoState(r["relpath"], r["size"], r["sha1"]) for r in rows}

    def put_photo(self, job: str, uid: str, state: PhotoState) -> None:
        self._write("INSERT OR REPLACE INTO photos (job, uid, relpath, size, sha1) VALUES (?, ?, ?, ?, ?)",
                    (job, uid, state.relpath, state.size, state.sha1))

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

    def left_folders(self, job: str) -> list[Folder]:
        """Ordner, die nicht mehr zum Job gehören, deren Dateien aber noch im Backup liegen. Ohne Pfad ist nur der Name belegt."""
        return [Folder(r["path"], r["name"]) for r in
                self.conn.execute("SELECT path, name FROM left_folders WHERE job = ? ORDER BY name", (job,))]

    def leave_folder(self, job: str, source: str, folder: Folder, relpaths: list[str]) -> None:
        """Der Index vergisst diese Dateien. Kommt der Ordner zurück, zählt dann, was wirklich noch im Backup liegt."""
        names = {rp.split("/")[0] for rp in relpaths} if not folder.name else set()
        with self.conn:
            self.conn.executemany("DELETE FROM files WHERE source = ? AND relpath = ?", [(source, rp) for rp in relpaths])
            self.conn.executemany("INSERT OR REPLACE INTO left_folders (job, name, path) VALUES (?, ?, ?)",
                                  [(job, folder.name, folder.path), *((job, name, "") for name in names)])

    def take_folder(self, job: str, name: str) -> None:
        """Der Ordner gehört wieder zum Job. Mit dem ersten kommen auch die Namen zurück, die nur seinetwegen belegt waren."""
        self._write("DELETE FROM left_folders WHERE job = ? AND (name = ? OR (? = '' AND path = ''))", (job, name, name))

    def start_run(self, log_path: str, mode: str = "backup", job: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, status, log_path, mode, job) VALUES (?, 'running', ?, ?, ?)",
            (_now(), log_path, mode, job),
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
        details: str = "",
    ) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, status=?, new_count=?, changed_count=?,"
            " deleted_count=?, failed_count=?, message=?, details=? WHERE id=?",
            (_now(), status, new, changed, deleted, failed, message, details, run_id),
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

    def runs(self, *, job: str | None = None, before: int | None = None, limit: int = 50) -> list[RunRow]:
        rows = self.conn.execute(
            "SELECT * FROM runs WHERE (?1 IS NULL OR job = ?1) AND (?2 IS NULL OR id < ?2) ORDER BY id DESC LIMIT ?3",
            (job, before, limit))
        return [RunRow(**dict(r)) for r in rows]

    def runs_since(self, job: str, start: datetime) -> list[RunRow]:
        """Beendete Läufe ab diesem Zeitpunkt, der älteste zuerst."""
        rows = self.conn.execute(
            "SELECT * FROM runs WHERE job = ? AND status != 'running' AND started_at >= ? ORDER BY id",
            (job, start.astimezone(timezone.utc).isoformat(timespec="seconds")))
        return [RunRow(**dict(r)) for r in rows]

    def run(self, run_id: int) -> RunRow | None:
        row = self.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return RunRow(**dict(row)) if row else None

    def uploaded_at(self, source: str, relpath: str) -> str | None:
        row = self.conn.execute("SELECT uploaded_at FROM files WHERE source = ? AND relpath = ?",
                                (source, relpath)).fetchone()
        return row["uploaded_at"] if row else None

    def add_version(self, job: str, relpath: str, *, saved_at: str, replaced_at: str, size: int, kind: str,
                    archive_path: str, sha1: str = "") -> None:
        self._write("INSERT INTO versions (job, relpath, saved_at, replaced_at, size, kind, archive_path, sha1)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (job, relpath, saved_at, replaced_at, size, kind, archive_path, sha1))

    def _versions(self, where: str, values: tuple) -> list[Version]:
        rows = self.conn.execute(f"SELECT * FROM versions WHERE {where} ORDER BY replaced_at DESC, id DESC", values)
        return [Version(**dict(r)) for r in rows]

    def versions(self, job: str, relpath: str) -> list[Version]:
        return self._versions("job = ? AND relpath = ?", (job, relpath))

    def versions_below(self, job: str, folder: str) -> list[Version]:
        prefix = f"{folder}/" if folder else ""
        return self._versions("job = ? AND substr(relpath, 1, ?) = ?", (job, len(prefix), prefix))

    def version(self, version_id: int) -> Version | None:
        return next(iter(self._versions("id = ?", (version_id,))), None)

    def drop_versions(self, job: str, archive_folder: str) -> None:
        prefix = archive_folder.rstrip("/") + "/"
        self._write("DELETE FROM versions WHERE job = ? AND substr(archive_path, 1, ?) = ?",
                    (job, len(prefix), prefix))

    def plan_state(self, job: str) -> PlanState | None:
        row = self.conn.execute("SELECT schedule, next_at, retries FROM plan_state WHERE job = ?", (job,)).fetchone()
        return PlanState(**dict(row)) if row else None

    def put_plan_state(self, job: str, state: PlanState) -> None:
        self._write("INSERT OR REPLACE INTO plan_state (job, schedule, next_at, retries) VALUES (?, ?, ?, ?)",
                    (job, state.schedule, state.next_at, state.retries))

    def drop_job(self, job: str) -> None:
        """Vergisst den Zeitplan und was von den Fotos schon da ist. Läufe und Versionen bleiben auffindbar."""
        self._write("DELETE FROM plan_state WHERE job = ?", (job,))
        self._write("DELETE FROM photos WHERE job = ?", (job,))
        self._write("DELETE FROM left_folders WHERE job = ?", (job,))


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
