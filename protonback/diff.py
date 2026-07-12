from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int
