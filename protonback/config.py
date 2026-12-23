from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import tomli_w


def config_dir() -> Path:
    default = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_CONFIG_DIR", str(default)))


def state_dir() -> Path:
    default = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_STATE_DIR", str(default)))


def config_path() -> Path:
    return config_dir() / "config.toml"


@dataclass
class Source:
    name: str
    local_path: str
    remote_path: str
    require_mount: bool = True


@dataclass
class SyncPair:
    name: str
    local_path: str
    remote_path: str  # voller Cloud-Pfad unter /my-files/
    require_mount: bool = True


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


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    general = data.get("general", {})
    return Config(
        remote_root=general.get("remote_root", Config.remote_root),
        archive_root=general.get("archive_root", Config.archive_root),
        archive_keep_days=int(general.get("archive_keep_days", Config.archive_keep_days)),
        schedule=general.get("schedule", Config.schedule),
        sources=[Source(**s) for s in data.get("sources", [])],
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
    _validate_sync(cfg.sync)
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
    path.write_text(tomli_w.dumps(doc))
