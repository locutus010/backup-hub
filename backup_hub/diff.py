from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int


@dataclass
class Diff:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)


WORK_DIR = ".backup-hub"  # Papierkorb und Zwischenablage des Syncs


def _raise(exc: OSError) -> None:
    raise exc


def scan_source(root: Path) -> dict[str, FileStat]:
    result: dict[str, FileStat] = {}
    for dirpath, dirs, files in os.walk(root, onerror=_raise):
        dirs[:] = [d for d in dirs if d != WORK_DIR]
        for name in files:
            path = Path(dirpath) / name
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue  # zwischen Auflisten und stat gelöscht
            if stat.S_ISREG(st.st_mode):
                result[path.relative_to(root).as_posix()] = FileStat(st.st_size, st.st_mtime_ns)
    return result


def compute_diff(
    local: Mapping[str, FileStat], indexed: Mapping[str, FileStat]
) -> Diff:
    diff = Diff()
    for relpath, st in local.items():
        old = indexed.get(relpath)
        if old is None:
            diff.new.append(relpath)
        elif (old.size, old.mtime_ns) != (st.size, st.mtime_ns):
            diff.changed.append(relpath)
    diff.deleted = sorted(set(indexed) - set(local))
    diff.new.sort()
    diff.changed.sort()
    return diff


ARCHIVE_FORMAT = "%Y-%m-%d_%H-%M-%S"


def archive_dir(archive_root: str, job_folder: str, moment: datetime) -> str:
    return f"{archive_root.rstrip('/')}/{job_folder.strip('/')}/{moment.strftime(ARCHIVE_FORMAT)}"


def file_sha1(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha1").hexdigest()
