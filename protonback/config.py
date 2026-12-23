from __future__ import annotations

import hashlib
import os
import secrets
import tomllib
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import tomli_w

from protonback import schedule as schedules


def config_dir() -> Path:
    default = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_CONFIG_DIR", str(default)))


def state_dir() -> Path:
    default = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_STATE_DIR", str(default)))


def config_path() -> Path:
    return config_dir() / "config.toml"


def new_id() -> str:
    return secrets.token_hex(4)


def _derived_id(kind: str, name: str) -> str:
    """Feste Kennung für Einträge, die von Hand ohne id angelegt wurden."""
    return hashlib.sha1(f"{kind}:{name}".encode()).hexdigest()[:8]


@dataclass
class Source:
    name: str
    local_path: str
    remote_path: str
    require_mount: bool = True
    id: str = ""
    schedule: str = "manual"
    paused: bool = False
    keep_days: int = 90  # Aufbewahrung alter Versionen, 0 = unbegrenzt

    def __post_init__(self) -> None:
        self.id = self.id or _derived_id("backup", self.name)


@dataclass
class SyncPair:
    name: str
    local_path: str
    remote_path: str  # voller Cloud-Pfad unter /my-files/
    require_mount: bool = True
    id: str = ""
    schedule: str = "manual"
    paused: bool = False

    def __post_init__(self) -> None:
        self.id = self.id or _derived_id("sync", self.name)


Job = Source | SyncPair


def kind(job: Job) -> str:
    return "backup" if isinstance(job, Source) else "sync"


@dataclass
class Config:
    # Reale Proton-Drive-Wurzel ist /my-files (siehe docs/proton-cli-findings.md)
    remote_root: str = "/my-files/backup/nas"
    archive_root: str = "/my-files/backup/archive"
    archive_keep_days: int = 90
    schedule: str = "*-*-* 03:00:00"
    sources: list[Source] = field(default_factory=list)
    sync_schedule: str = "hourly"
    sync: list[SyncPair] = field(default_factory=list)

    @property
    def jobs(self) -> list[Job]:
        return [*self.sources, *self.sync]

    def job(self, job_id: str) -> Job:
        for job in self.jobs:
            if job.id == job_id:
                return job
        raise KeyError(job_id)

    def only(self, job: Job) -> Config:
        """Dieselben Einstellungen mit genau einem Job."""
        backup = kind(job) == "backup"
        return replace(self, sources=[job] if backup else [], sync=[] if backup else [job])


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    general = data.get("general", {})
    keep_days = int(general.get("archive_keep_days", Config.archive_keep_days))
    return Config(
        remote_root=general.get("remote_root", Config.remote_root),
        archive_root=general.get("archive_root", Config.archive_root),
        archive_keep_days=keep_days,
        schedule=general.get("schedule", Config.schedule),
        sources=[Source(**({"keep_days": keep_days} | s)) for s in data.get("sources", [])],
        sync_schedule=general.get("sync_schedule", Config.sync_schedule),
        sync=[SyncPair(**s) for s in data.get("sync", [])],
    )


def validate(cfg: Config) -> None:
    names = [s.name for s in cfg.sources]
    if len(names) != len(set(names)):
        raise ValueError("Quellen-Namen müssen eindeutig sein.")
    for s in cfg.sources:
        if not s.name or not s.local_path or not s.remote_path.strip("/"):
            raise ValueError("Quelle unvollständig: Name, lokaler Pfad und Remote-Pfad sind Pflicht.")
    for root in (cfg.remote_root, cfg.archive_root):
        if not root.startswith("/my-files/"):
            raise ValueError(f"Cloud-Pfad muss unter /my-files/ liegen: {root}")
    if cfg.archive_keep_days < 0:
        raise ValueError("Archiv-Aufbewahrung darf nicht negativ sein.")
    targets = [f"{cfg.remote_root.rstrip('/')}/{s.remote_path.strip('/')}/" for s in cfg.sources]
    targets.append(cfg.archive_root.rstrip("/") + "/")
    for job in cfg.jobs:
        schedules.parse(job.schedule)
    if any(s.keep_days < 0 for s in cfg.sources):
        raise ValueError("Aufbewahrung darf nicht negativ sein.")
    _validate_sync(cfg.sync)
    if len({job.id for job in cfg.jobs}) != len(cfg.jobs):
        raise ValueError("Zwei Jobs haben dieselbe Kennung.")
    _no_overlap("Cloud-Pfade", targets + [p.remote_path.rstrip("/") + "/" for p in cfg.sync])


def _validate_sync(pairs: list[SyncPair]) -> None:
    if len({p.name for p in pairs}) != len(pairs):
        raise ValueError("Sync-Namen müssen eindeutig sein.")
    for p in pairs:
        if not p.name or not p.local_path or not p.remote_path:
            raise ValueError("Sync unvollständig: Name, lokaler Pfad und Remote-Pfad sind Pflicht.")
        if not os.path.isabs(p.local_path):
            raise ValueError(f"Lokaler Sync-Pfad muss absolut sein: {p.local_path}")
        parts = p.remote_path.rstrip("/").split("/")
        if parts[:2] != ["", "my-files"] or len(parts) < 3 or {"", ".", ".."} & set(parts[1:]):
            raise ValueError(f"Cloud-Pfad muss unter /my-files/ liegen: {p.remote_path}")
    _no_overlap("Lokale Sync-Ordner", [os.path.normpath(p.local_path) + "/" for p in pairs])


def _no_overlap(what: str, paths: list[str]) -> None:
    for i, a in enumerate(paths):
        for b in paths[i + 1:]:
            if a.startswith(b) or b.startswith(a):
                raise ValueError(f"{what} überschneiden sich: {a} und {b}")


def save(cfg: Config, path: Path | None = None) -> None:
    validate(cfg)
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "general": {
            "remote_root": cfg.remote_root,
            "archive_root": cfg.archive_root,
            "archive_keep_days": cfg.archive_keep_days,
            "schedule": cfg.schedule,
            "sync_schedule": cfg.sync_schedule,
        },
        "sources": [asdict(s) for s in cfg.sources],
        "sync": [asdict(s) for s in cfg.sync],
    }
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(tomli_w.dumps(doc))
    os.replace(draft, path)  # ein Abbruch hinterlässt nie eine halbe Datei
