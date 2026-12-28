"""Zeitpläne der Jobs. Reine Rechnung mit der Wanduhr, ohne Uhr und Threads."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta

DAYS = ("Montags", "Dienstags", "Mittwochs", "Donnerstags", "Freitags", "Samstags", "Sonntags")
PATTERN = re.compile(r"(manual|hourly|connect)|(daily) ([01]\d|2[0-3]):([0-5]\d)|(weekly) ([0-6]) ([01]\d|2[0-3]):([0-5]\d)")


@dataclass(frozen=True)
class Schedule:
    kind: str  # "manual", "hourly", "daily", "weekly", "connect" (sobald die Platte da ist)
    time: time | None = None
    weekday: int | None = None  # 0 = Montag


def parse(text: str) -> Schedule:
    m = PATTERN.fullmatch(text)
    if not m:
        raise ValueError(f"Ungültiger Zeitplan: {text!r}")
    if m[1]:
        return Schedule(m[1])
    if m[2]:
        return Schedule("daily", time(int(m[3]), int(m[4])))
    return Schedule("weekly", time(int(m[7]), int(m[8])), int(m[6]))


def next_after(s: Schedule, moment: datetime) -> datetime | None:
    """Der nächste Termin nach moment, nie moment selbst."""
    if s.kind in ("manual", "connect"):
        return None
    if s.kind == "hourly":
        return moment.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    candidate = datetime.combine(moment.date(), s.time)
    step = timedelta(days=1)
    if s.kind == "weekly":
        candidate += timedelta(days=(s.weekday - moment.weekday()) % 7)
        step = timedelta(days=7)
    return candidate if candidate > moment else candidate + step


def describe(s: Schedule) -> str:
    if s.kind == "manual":
        return "Nur von Hand"
    if s.kind == "hourly":
        return "Stündlich"
    if s.kind == "connect":
        return "Bei jedem Anschließen"
    return f"{DAYS[s.weekday] if s.kind == 'weekly' else 'Täglich'} um {s.time:%H:%M}"
