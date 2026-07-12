from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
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


def scan_source(root: Path) -> dict[str, FileStat]:
    result: dict[str, FileStat] = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        st = path.stat()
        result[path.relative_to(root).as_posix()] = FileStat(st.st_size, st.st_mtime_ns)
    return result


def compute_diff(
    local: Mapping[str, FileStat], indexed: Mapping[str, FileStat]
) -> Diff:
    diff = Diff()
    for relpath, stat in local.items():
        old = indexed.get(relpath)
        if old is None:
            diff.new.append(relpath)
        elif (old.size, old.mtime_ns) != (stat.size, stat.mtime_ns):
            diff.changed.append(relpath)
    diff.deleted = sorted(set(indexed) - set(local))
    diff.new.sort()
    diff.changed.sort()
    return diff


def archive_dir(archive_root: str, day: date) -> str:
    return f"{archive_root.rstrip('/')}/{day.isoformat()}"
