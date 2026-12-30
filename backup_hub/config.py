from __future__ import annotations

import hashlib
import os
import re
import secrets
import tomllib
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import tomli_w

from backup_hub import schedule as schedules
from backup_hub.cloud import CLOUDS


def config_dir() -> Path:
    default = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "backup-hub"
    return Path(os.environ.get("BACKUP_HUB_CONFIG_DIR", str(default)))


def state_dir() -> Path:
    default = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "backup-hub"
    return Path(os.environ.get("BACKUP_HUB_STATE_DIR", str(default)))


def config_path() -> Path:
    return config_dir() / "config.toml"


MOST_DAYS = 36500


class UnknownJob(KeyError):
    pass


def new_id() -> str:
    return secrets.token_hex(4)


def _derived_id(kind: str, name: str) -> str:
    """Feste Kennung für Einträge, die von Hand ohne id angelegt wurden."""
    return hashlib.sha1(f"{kind}:{name}".encode()).hexdigest()[:8]


@dataclass(frozen=True)
class Folder:
    """Ein NAS-Ordner eines Backups und sein Platz im Ziel."""

    path: str
    name: str = ""  # Unterordner im Ordner des Jobs, steht seit dem Hinzufügen fest. "" = direkt darin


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
    cloud: str = "proton"  # Schlüssel aus CLOUDS, nach dem Anlegen fest
    disk: str = ""  # Kennung der Platte, wenn cloud = "disk", ebenfalls fest
    disk_name: str = ""  # ihr Ordner unter /mnt/disks, nur zum Anzeigen
    folder: str = ""  # Folder.name von local_path
    more: list[Folder] = field(default_factory=list)  # weitere NAS-Ordner

    def __post_init__(self) -> None:
        self.id = self.id or _derived_id("backup", self.name)
        self.more = [Folder(**f) if isinstance(f, dict) else f for f in self.more]

    @property
    def folders(self) -> list[Folder]:
        return [Folder(self.local_path, self.folder), *self.more]

    def folder_of(self, relpath: str) -> Folder | None:
        """Zu welchem NAS-Ordner ein Pfad im Ziel gehört."""
        first, slash, _ = relpath.partition("/")
        places = {f.name: f for f in self.folders}
        return slash and first and places.get(first) or places.get("")

    def on_nas(self, relpath: str) -> Path:
        folder = self.folder_of(relpath)
        if folder is None:
            raise KeyError(relpath)
        return Path(folder.path) / (relpath[len(folder.name) + 1:] if folder.name else relpath)


@dataclass
class SyncPair:
    name: str
    local_path: str
    remote_path: str  # voller Cloud-Pfad
    require_mount: bool = True
    id: str = ""
    schedule: str = "manual"
    paused: bool = False
    cloud: str = "proton"
    trash_days: int = 30  # so lange bleibt Gelöschtes im NAS-Papierkorb, 0 = unbegrenzt

    def __post_init__(self) -> None:
        self.id = self.id or _derived_id("sync", self.name)

    def on_nas(self, relpath: str) -> Path:
        return Path(self.local_path) / relpath


@dataclass
class PhotoJob:
    """Lädt die Foto-Zeitleiste aufs NAS, nie zurück."""

    name: str
    local_path: str
    require_mount: bool = True
    id: str = ""
    schedule: str = "manual"
    paused: bool = False
    cloud: str = "proton"

    def __post_init__(self) -> None:
        self.id = self.id or _derived_id("photos", self.name)


Job = Source | SyncPair | PhotoJob
LISTS = {"backup": "sources", "sync": "sync", "photos": "photos"}  # Art des Jobs -> Liste in Config


def kind(job: Job) -> str:
    return {Source: "backup", SyncPair: "sync", PhotoJob: "photos"}[type(job)]


def nas_folders(job: Job) -> list[str]:
    return [f.path for f in job.folders] if isinstance(job, Source) else [job.local_path]


@dataclass(frozen=True)
class Roots:
    """Wo Backups, frühere Fassungen und Gelöschtes eines Anbieters liegen."""

    backups: str
    archive: str
    deleted: str


FORMER_ARCHIVE = {"proton": "/my-files/backup/archive", "filen": "/backup/archive"}  # Vorgabe bis 0.9.1, für beides zusammen


def _roots(cloud: str, saved: dict) -> Roots:
    info = CLOUDS[cloud]
    backups, archive = saved.get("remote_root", info.backups), saved.get("archive_root", info.archive)
    if "deleted_root" in saved:
        return Roots(backups, archive, saved["deleted_root"])
    # Von vor der Trennung: Die alte Vorgabe zieht um, ein selbst gewählter Ordner bleibt. Gelöschtes kommt daneben.
    if archive == FORMER_ARCHIVE[cloud]:
        archive = info.archive
    return Roots(backups, archive, f"{archive.rstrip('/').rsplit('/', 1)[0]}/{info.deleted.rsplit('/', 1)[1]}")


@dataclass
class Config:
    remote_root: str = CLOUDS["proton"].backups  # diese drei gelten für Proton
    archive_root: str = CLOUDS["proton"].archive
    deleted_root: str = CLOUDS["proton"].deleted
    filen: Roots = Roots(CLOUDS["filen"].backups, CLOUDS["filen"].archive, CLOUDS["filen"].deleted)
    sources: list[Source] = field(default_factory=list)
    sync: list[SyncPair] = field(default_factory=list)
    photos: list[PhotoJob] = field(default_factory=list)
    order: list[str] = field(default_factory=list)  # Kennungen in der vom Nutzer gewählten Reihenfolge, leer = nie sortiert

    @property
    def jobs(self) -> list[Job]:
        place = {job_id: i for i, job_id in enumerate(self.order)}
        return sorted([*self.sources, *self.sync, *self.photos], key=lambda job: place.get(job.id, len(self.order)))

    def of_kind(self, kind: str) -> list[Job]:
        return getattr(self, LISTS[kind])

    def roots(self, cloud: str) -> Roots:
        if cloud == "disk":
            return Roots(CLOUDS["disk"].backups, CLOUDS["disk"].archive, CLOUDS["disk"].deleted)
        return self.filen if cloud == "filen" else Roots(self.remote_root, self.archive_root, self.deleted_root)

    def job(self, job_id: str) -> Job:
        for job in self.jobs:
            if job.id == job_id:
                return job
        raise UnknownJob(job_id)

    def only(self, job: Job) -> Config:
        """Dieselben Einstellungen mit genau einem Job."""
        return replace(self, **{name: [job] if name == LISTS[kind(job)] else [] for name in LISTS.values()})


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    general = data.get("general", {})
    proton = _roots("proton", general)
    keep_days = int(general.get("archive_keep_days", Source.keep_days))  # früher für alle gemeinsam
    return Config(
        remote_root=proton.backups,
        archive_root=proton.archive,
        deleted_root=proton.deleted,
        filen=_roots("filen", data.get("filen", {})),
        sources=[Source(**({"keep_days": keep_days} | s)) for s in data.get("sources", [])],
        sync=[SyncPair(**s) for s in data.get("sync", [])],
        photos=[PhotoJob(**p) for p in data.get("photos", [])],
        order=list(general.get("order", [])),
    )


def validate(cfg: Config) -> None:
    for job in cfg.jobs:
        if job.cloud not in CLOUDS:
            raise ValueError(f"Unbekannte Cloud: {job.cloud}")
    names = [s.name for s in cfg.sources]
    if len(names) != len(set(names)):
        raise ValueError("Quellen-Namen müssen eindeutig sein.")
    for s in cfg.sources:
        if not s.name or not all(nas_folders(s)) or not s.remote_path.strip("/"):
            raise ValueError("Quelle unvollständig: Name, lokaler Pfad und Remote-Pfad sind Pflicht.")
        if not _plain(s.remote_path.strip("/")):
            raise ValueError(f"Cloud-Ordner ungültig: {s.remote_path}")
        _no_overlap("NAS-Ordner", [os.path.normpath(path) + "/" for path in nas_folders(s)])
        names = [f.name for f in s.folders]
        if len({name.casefold() for name in names}) != len(names) or any(name and ("/" in name or not _plain(name)) for name in names):
            raise ValueError(f"Die Unterordner von „{s.name}“ im Backup sind nicht eindeutig oder ungültig.")
    for cloud in CLOUDS:
        roots = cfg.roots(cloud)
        for path in (roots.backups, roots.archive, roots.deleted):
            _check_cloud_path(cloud, path)
    for job in cfg.jobs:
        if schedules.parse(job.schedule).kind == "connect" and job.cloud != "disk":
            raise ValueError("„Bei jedem Anschließen“ geht nur bei einem Backup auf eine Platte.")
    for s in cfg.sources:
        if bool(re.fullmatch(r"[0-9a-f]{16}", s.disk)) != (s.cloud == "disk") or (s.disk and s.cloud != "disk"):
            raise ValueError("Bitte wähle eine Platte aus.")
    if any(s.keep_days < 0 for s in cfg.sources):
        raise ValueError("Aufbewahrung darf nicht negativ sein.")
    _validate_sync(cfg.sync)
    _validate_photos(cfg)
    if len({job.id for job in cfg.jobs}) != len(cfg.jobs):
        raise ValueError("Zwei Jobs haben dieselbe Kennung.")
    for cloud, disk in {(name, "") for name in CLOUDS} | {(s.cloud, s.disk) for s in cfg.sources}:
        info, roots = CLOUDS[cloud], cfg.roots(cloud)
        paths = [f"{roots.backups.rstrip('/')}/{s.remote_path.strip('/')}/" for s in cfg.sources if (s.cloud, s.disk) == (cloud, disk)]
        paths += [roots.archive.rstrip("/") + "/", roots.deleted.rstrip("/") + "/"]
        paths += [p.remote_path.rstrip("/") + "/" for p in cfg.sync if p.cloud == cloud]
        _no_overlap("Cloud-Pfade", paths, info.folds_case)


def _check_cloud_path(cloud: str, path: str) -> None:
    root = CLOUDS[cloud].root + "/"
    if not path.startswith(root) or not _plain(path[1:]) or not path[len(root):].strip("/"):
        raise ValueError(f"Cloud-Pfad muss unter {root} liegen: {path}")


def _plain(path: str) -> bool:
    return not {"", ".", ".."} & set(path.rstrip("/").split("/"))


def _validate_sync(pairs: list[SyncPair]) -> None:
    if len({p.name for p in pairs}) != len(pairs):
        raise ValueError("Sync-Namen müssen eindeutig sein.")
    for p in pairs:
        if CLOUDS[p.cloud].local:
            raise ValueError("Einen Sync gibt es nur mit einer Cloud. Für eine Platte leg ein Backup an.")
        if not p.name or not p.local_path or not p.remote_path:
            raise ValueError("Sync unvollständig: Name, lokaler Pfad und Remote-Pfad sind Pflicht.")
        if not os.path.isabs(p.local_path):
            raise ValueError(f"Lokaler Sync-Pfad muss absolut sein: {p.local_path}")
        _check_cloud_path(p.cloud, p.remote_path)
        if not 0 <= p.trash_days <= MOST_DAYS:
            raise ValueError(f"Tage im NAS-Papierkorb: erlaubt sind 0 (nie automatisch leeren) bis {MOST_DAYS}.")
    _no_overlap("Lokale Sync-Ordner", [os.path.normpath(p.local_path) + "/" for p in pairs])


def _validate_photos(cfg: Config) -> None:
    if len({p.name for p in cfg.photos}) != len(cfg.photos):
        raise ValueError("Die Namen der Foto-Jobs müssen eindeutig sein.")
    for p in cfg.photos:
        if not CLOUDS[p.cloud].photos:
            raise ValueError(f"Fotos laden geht mit {CLOUDS[p.cloud].label} nicht.")
        if not p.name or not os.path.isabs(p.local_path):
            raise ValueError("Foto-Job unvollständig: Name und ein absoluter lokaler Pfad sind Pflicht.")
    folder = lambda job: os.path.normpath(job.local_path) + "/"
    _no_overlap("Foto-Ordner", [folder(p) for p in cfg.photos])
    for p in cfg.photos:
        for pair in cfg.sync:
            if folder(p).startswith(folder(pair)) or folder(pair).startswith(folder(p)):
                raise ValueError(f"Der Foto-Ordner {p.local_path} überschneidet sich mit dem Sync „{pair.name}“. Der würde die Fotos "
                                 "wieder hochladen. Nimm einen eigenen Ordner.")


def _no_overlap(what: str, paths: list[str], folds_case: bool = False) -> None:
    seen = [path.lower() if folds_case else path for path in paths]
    for i, a in enumerate(paths):
        for j, b in enumerate(paths[i + 1:], i + 1):
            if seen[i].startswith(seen[j]) or seen[j].startswith(seen[i]):
                raise ValueError(f"{what} überschneiden sich: {a} und {b}")


def save(cfg: Config, path: Path | None = None) -> None:
    validate(cfg)
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "general": {
            "remote_root": cfg.remote_root,
            "archive_root": cfg.archive_root,
            "deleted_root": cfg.deleted_root,
        } | ({"order": [job.id for job in cfg.jobs]} if cfg.order else {}),
        "filen": {"remote_root": cfg.filen.backups, "archive_root": cfg.filen.archive, "deleted_root": cfg.filen.deleted},
        # Ohne weitere Ordner bleibt die Datei auch für ältere Versionen lesbar.
        "sources": [{k: v for k, v in asdict(s).items() if v or k not in ("folder", "more")} for s in cfg.sources],
        "sync": [asdict(s) for s in cfg.sync],
        "photos": [asdict(p) for p in cfg.photos],
    }
    draft = path.with_name(path.name + ".tmp")
    draft.write_text(tomli_w.dumps(doc))
    os.replace(draft, path)  # ein Abbruch hinterlässt nie eine halbe Datei
