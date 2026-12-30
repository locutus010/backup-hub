from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from backup_hub.cloud import (AuthError, Cancelled, CliMissing, Cloud, CloudError, Node, NotFoundError,
                              TargetProblem, UnsupportedNameError)
from backup_hub.config import Config, Folder, Source, nas_folders
from backup_hub.db import Database
from backup_hub.diff import ARCHIVE_FORMAT, FileStat, archive_dir, compute_diff, file_sha1, scan_source

RETRIES = 3
RETRY_SLEEP = 2.0
RECONNECT = (15.0, 45.0, 60.0)  # Pausen, wenn die Cloud beim Start eines Laufs nicht erreichbar ist
BATCH_FILES = 50
BATCH_BYTES = 256 * 1024 * 1024


@dataclass
class Progress:
    total: int
    done: int
    current: str


@dataclass
class RunResult:
    status: str = "ok"
    message: str = ""
    new: int = 0
    changed: int = 0
    deleted: int = 0
    failed: int = 0
    planned: list[tuple[str, str]] = field(default_factory=list)  # nur beim Probelauf: (Aktion, Pfad)


def is_mounted(path: str) -> bool:
    root = os.environ.get("BACKUP_HUB_NAS_ROOT")
    if not root:
        return os.path.ismount(path)
    # Im Container ist oft nur ein Ordner darüber eingebunden, etwa die ganze Freigabe.
    root, path = os.path.normpath(root), os.path.normpath(path)
    while path == root or path.startswith(root + "/"):
        if os.path.ismount(path):
            return True
        path = os.path.dirname(path)
    return False


def _check_sources(cfg: Config) -> str | None:
    for src in cfg.sources:
        for path in nas_folders(src):
            if not os.path.isdir(path):
                return f"Quelle fehlt: {path}"
            if src.require_mount and not is_mounted(path):
                return f"Mount fehlt: {path}"
    return None


def _login_problem(client: Cloud) -> str | None:
    return None if client.check_session() else f"Anmeldung bei {client.info.label} abgelaufen — bitte neu anmelden."


def _preflight(cfg: Config, client: Cloud) -> str | None:
    problem = _check_sources(cfg)
    if problem:
        return problem
    try:
        return _login_problem(client)
    except TargetProblem as exc:
        return str(exc)
    except CloudError as exc:
        return f"{client.info.label} nicht erreichbar: {exc}"


def _connect(cfg: Config, client: Cloud, log: logging.Logger,
             on_progress: Callable[[Progress], None] | None) -> str | None:
    """Preflight am Anfang eines Laufs. Noch ist nichts geändert, deshalb wartet er einen kurzen Ausfall der Cloud ab."""
    label = client.info.label
    show = on_progress or (lambda progress: None)
    for attempt, seconds in enumerate(RECONNECT, 1):
        problem = _check_sources(cfg)
        if problem:
            return problem
        try:
            return _login_problem(client)
        except (CliMissing, TargetProblem) as exc:
            return str(exc)
        except CloudError as exc:
            log.warning("%s nicht erreichbar: %s Neuer Versuch (%d von %d) in %d Sekunden.",
                        label, exc, attempt, len(RECONNECT), seconds)
        show(Progress(0, 0, f"{label} ist gerade nicht erreichbar, neuer Versuch folgt …"))
        client.pause(seconds)
        show(Progress(0, 0, ""))
    return _preflight(cfg, client)


def _printable(text: str) -> str:
    """Macht Dateinamen anzeigbar, die kein gültiges UTF-8 sind."""
    return text.encode("utf-8", "backslashreplace").decode()


def remote_path(root: str, src: Source, relpath: str) -> str:
    return "/".join([root.rstrip("/"), src.remote_path.strip("/"), relpath])


def cloud_root(cfg: Config, src: Source) -> str:
    return remote_path(cfg.roots(src.cloud).backups, src, "").rstrip("/")


def state_key(cloud: str, path: str) -> str:
    """Unter diesem Schlüssel merkt sich der Index ein Cloud-Ziel. Proton war zuerst da und trägt keine Vorsilbe."""
    return path if cloud == "proton" else f"{cloud}:{path}"


def index_key(cfg: Config, src: Source) -> str:
    """Der Index gilt für ein Cloud-Ziel: Ein neuer Cloud-Pfad bekommt eine vollständige Sicherung."""
    return state_key(f"{src.cloud}:{src.disk}" if src.disk else src.cloud, cloud_root(cfg, src))


@dataclass
class _Upload:
    src: Source
    kind: str  # "new" oder "changed", zugleich der Zähler in RunResult
    relpath: str
    stat: FileStat
    before: FileStat | None = None  # was der Index zuletzt als gesichert kannte

    @property
    def local(self) -> Path:
        return self.src.on_nas(self.relpath)


def _name_problem(client: Cloud, up: _Upload) -> str | None:
    try:
        up.relpath.encode()
    except UnicodeEncodeError:
        return "Dateiname ist kein gültiges UTF-8"
    return client.name_problem(up.local)


def _groups(uploads: list[_Upload]) -> list[list[_Upload]]:
    """Fasst Dateien desselben Ordners zusammen, begrenzt nach Anzahl und Größe."""
    folders: dict[tuple[str, Path], list[_Upload]] = {}
    for up in uploads:
        folders.setdefault((up.src.name, up.local.parent), []).append(up)
    result = []
    for files in folders.values():
        group, size = [], 0
        for up in files:
            if group and (len(group) >= BATCH_FILES or size + up.stat.size > BATCH_BYTES):
                result.append(group)
                group, size = [], 0
            group.append(up)
            size += up.stat.size
        result.append(group)
    return result


def run_backup(cfg: Config, db: Database, client: Cloud, log: logging.Logger,
               on_progress: Callable[[Progress], None] | None = None,
               now: datetime | None = None, *, dry_run: bool = False) -> RunResult:
    try:
        problem = _connect(cfg, client, log, on_progress)
    except Cancelled:
        return RunResult("stopped", "Angehalten.")
    if problem:
        return RunResult("failed", problem)

    deletions: list[_Gone] = []
    uploads: list[_Upload] = []
    twins: dict[str, str] = {}
    clashes: list[str] = []
    for src in cfg.sources:
        indexed, left = db.entries(index_key(cfg, src)), {f.name for f in db.left_folders(src.id)}
        try:
            local, hidden = _scan(client, src, {src.folder_of(rp) for rp in indexed})
        except OSError as exc:
            return RunResult("failed", f"Quelle nicht lesbar: {exc}")
        except _Empty as exc:
            return RunResult("failed", f"Quelle ist leer, Abbruch zur Sicherheit: {exc}")
        clashes += hidden
        # Was zu keinem Ordner des Jobs mehr gehört, ist nicht gelöscht. Es bleibt im Backup liegen.
        indexed = {rp: st for rp, st in indexed.items() if rp in local or src.folder_of(rp) and rp.split("/")[0] not in left}
        try:
            there = client.inventory(cloud_root(cfg, src))
        except Cancelled:
            return RunResult("stopped", "Angehalten.")
        except CloudError as exc:
            return RunResult("failed", str(exc))
        if there is not None:  # Was im Ziel fehlt oder beschädigt ist, zählt nicht als gesichert.
            indexed = {rp: st for rp, st in indexed.items() if rp not in local or there.get(rp) == st.size}
        found = _case_twins(client, local, indexed)
        twins |= found
        d = compute_diff({rp: st for rp, st in local.items() if rp not in found}, indexed)
        deletions += [_Gone(src, rp, indexed[rp].size) for rp in d.deleted]
        uploads += [_Upload(src, "new", rp, local[rp]) for rp in d.new]
        uploads += [_Upload(src, "changed", rp, local[rp], indexed[rp]) for rp in d.changed]
    problem = _check_sources(cfg)
    if problem:
        return RunResult("failed", problem)

    for rp, kept in twins.items():
        log.error("Übersprungen: %s unterscheidet sich nur in Groß- und Kleinschreibung von %s. Für %s ist das derselbe "
                  "Name, bitte umbenennen.", _printable(rp), _printable(kept), client.info.label)

    for name in sorted({rp.split("/")[0] for rp in clashes}):
        log.error("Übersprungen: %s, denn im Backup liegt unter diesem Namen schon ein anderer Ordner des Jobs. Bitte umbenennen.",
                  _printable(name))

    if dry_run:
        words = {"new": "kopieren" if client.info.local else "hochladen", "changed": "neue Version"}
        planned = [("ins Archiv", g.relpath) for g in deletions] + [(words[u.kind], u.relpath) for u in uploads]
        planned += [("übersprungen", rp) for rp in [*twins, *clashes]]
        for action, rp in planned:
            log.info("%s: %s", action, _printable(rp))
        return RunResult(message=f"Probelauf: {len(planned)} Aktion(en), nichts geändert.",
                         planned=[(action, _printable(rp)) for action, rp in planned])
    run = _Run(cfg, db, client, log, on_progress, now or datetime.now())
    run.result.failed = len(twins) + len(clashes)
    return run.execute(deletions, uploads)


class _Empty(Exception):
    pass


def _scan(client: Cloud, src: Source, known: set[Folder | None]) -> tuple[dict[str, FileStat], list[str]]:
    """Alle Dateien des Jobs unter ihrem Pfad im Ziel, und die, deren Platz schon einem anderen Ordner gehört."""
    fold, files, hidden = client.info.fold, {}, []
    names = {fold(f.name) for f in src.folders if f.name}
    for folder in src.folders:
        found = scan_source(Path(folder.path))
        if folder in known and not found:
            raise _Empty(folder.path)
        for rp, st in sorted(found.items()):
            if folder.name:
                files[f"{folder.name}/{rp}"] = st
            elif fold(rp.split("/")[0]) in names:
                hidden.append(rp)
            else:
                files[rp] = st
    return files, hidden


def _case_twins(client: Cloud, local: dict[str, FileStat], indexed: dict[str, FileStat]) -> dict[str, str]:
    """Pfade, die in der Cloud einen anderen überschreiben würden, und wer dort den Vorrang hat."""
    first: dict[str, str] = {}
    twins = {}
    for relpath in sorted(local, key=lambda rp: (rp not in indexed, rp)):
        kept = first.setdefault(client.info.fold(relpath), relpath)
        if kept != relpath:
            twins[relpath] = kept
    return twins


@dataclass
class _Gone:
    src: Source
    relpath: str
    size: int


class _Stop(Exception):
    """Der ganze Lauf endet; Status und Meldung stehen im Ergebnis."""


class _Run:
    def __init__(self, cfg: Config, db: Database, client: Cloud, log: logging.Logger,
                 on_progress: Callable[[Progress], None] | None, now: datetime):
        self.cfg, self.db, self.client, self.log, self.now = cfg, db, client, log, now
        self.on_progress = on_progress
        self.result = RunResult()
        self.total = self.done = 0
        self.present: dict[str, dict[str, Node]] = {}  # Cloud-Ordner -> Name -> Datei
        self.roots: dict[str, bool] = {}  # gab es den Cloud-Ordner des Jobs schon vor dem ersten Upload?

    def execute(self, deletions: list[_Gone], uploads: list[_Upload]) -> RunResult:
        self.total = len(deletions) + len(uploads)
        self.log.info("Lauf startet: %d Aufgabe(n)", self.total)
        try:
            self._make_room(uploads)
            for gone in deletions:
                self.progress(f"{gone.src.name}/{gone.relpath}")
                self._delete(gone)
                self.done += 1
            for group in _groups(self._uploadable(uploads)):
                more = f" und {len(group) - 1} weitere" if len(group) > 1 else ""
                self.progress(f"{group[0].src.name}/{group[0].relpath}{more}")
                self._upload(group)
                self.done += len(group)
            self.progress("")
        except Cancelled:
            self.result.status, self.result.message = "stopped", "Angehalten."
            return self.result
        except _Stop:
            return self.result
        for src in self.cfg.sources:
            self._cleanup(src)
        if self.result.failed:
            self.result.status = "ok_with_errors"
            self.result.message = (f"{self.result.failed} Datei(en) fehlgeschlagen — "
                                   "nächster Lauf versucht es erneut.")
        elif self.client.info.local:
            self.result.message = "Alles ist auf der Platte. Läuft kein weiterer Job, kann sie ausgehängt werden."
        return self.result

    def _make_room(self, uploads: list[_Upload]) -> None:
        """Reicht der Platz? Bevor ein Lauf daran scheitert, müssen abgelaufene alte Versionen weichen."""
        def missing() -> bool:
            room = self.client.room()
            return room is not None and need > room

        try:
            need = sum(up.stat.size for up in uploads)
            if not missing():
                return
            need = sum(up.stat.size for up in uploads if not self._already_there(up))
            if not missing():
                return
            for src in self.cfg.sources:
                self._cleanup(src)
            if not missing():
                return
            message = f"Der Platz auf der Platte reicht nicht: Gebraucht werden {_amount(need)}, frei sind {_amount(self.client.room())}."
        except (CloudError, OSError) as exc:
            message = str(exc)
        self.result.status, self.result.message = "failed", message
        raise _Stop

    def _already_there(self, up: _Upload) -> bool:
        node = self._in_cloud(up.src, self._target(up.src, up.relpath).rsplit("/", 1)[0]).get(self.client.info.fold(up.local.name))
        return bool(node) and self._same_content(up, node)

    def progress(self, current: str) -> None:
        if self.on_progress:
            self.on_progress(Progress(self.total, self.done, _printable(current)))

    def fail(self, target: str, reason: object) -> None:
        self.log.error("Fehlgeschlagen: %s (%s)", target, reason)
        self.result.failed += 1
        # Liegt es an Netz, Anmeldung oder NAS, würden auch alle weiteren Dateien scheitern.
        problem = _preflight(self.cfg, self.client)
        if problem:
            self.result.status, self.result.message = "failed", problem
            raise _Stop

    def _target(self, src: Source, relpath: str) -> str:
        return remote_path(self.cfg.roots(src.cloud).backups, src, relpath)

    def _archive_path(self, src: Source, relpath: str) -> str:
        return f"{archive_dir(self.cfg.roots(src.cloud).archive, src.remote_path, self.now)}/{relpath}"

    def _deleted_path(self, src: Source, relpath: str) -> str:
        return f"{archive_dir(self.cfg.roots(src.cloud).deleted, src.remote_path, self.now)}/{relpath}"

    def _add_version(self, src: Source, relpath: str, kind: str, size: int, sha1: str = "", modified: str = "",
                     archived: str | None = None) -> None:
        saved_at = self.db.uploaded_at(index_key(self.cfg, src), relpath) or modified
        self.db.add_version(src.id, relpath, saved_at=saved_at, size=size, kind=kind, sha1=sha1,
                            replaced_at=self.now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                            archive_path=archived or self._archive_path(src, relpath))

    def _already_kept(self, up: _Upload, node: Node) -> bool:
        """Liegt genau diese Fassung nach einem gescheiterten Upload schon im Archiv?"""
        newest = next(iter(self.db.versions(up.src.id, up.relpath)), None)
        uploaded_at = self.db.uploaded_at(index_key(self.cfg, up.src), up.relpath)
        # Eine ältere Kopie gleichen Inhalts zählt nicht, sie würde zu früh aufgeräumt.
        return bool(node.sha1 and newest and uploaded_at and newest.sha1 == node.sha1 and newest.replaced_at >= uploaded_at
                    and self.client.exists(newest.archive_path))  # jemand könnte das Archiv geleert haben

    # --- Gelöschtes

    def _delete(self, gone: _Gone) -> None:
        target, archived = self._target(gone.src, gone.relpath), self._deleted_path(gone.src, gone.relpath)
        key = index_key(self.cfg, gone.src)
        try:
            moved = _archive(self.client, target, archived.rsplit("/", 1)[0], self.log)
        except CloudError as exc:
            return self.fail(target, exc)
        if moved:
            self._add_version(gone.src, gone.relpath, "deleted", gone.size, archived=archived)
        self.db.remove_file(key, gone.relpath)
        self.result.deleted += 1
        self.log.info("Archiviert: %s", target)

    # --- Neues und Geändertes

    def _uploadable(self, uploads: list[_Upload]) -> list[_Upload]:
        possible = []
        for up in uploads:
            reason = _name_problem(self.client, up)
            if reason:
                self.log.error("Übersprungen: %s (%s)", _printable(up.relpath), _printable(reason))
                self.result.failed += 1
                self.done += 1
            else:
                possible.append(up)
        return possible

    def _uploaded(self, up: _Upload) -> None:
        self.db.upsert_file(index_key(self.cfg, up.src), up.relpath, up.stat)
        setattr(self.result, up.kind, getattr(self.result, up.kind) + 1)
        self.log.info("%s (%s): %s", "Kopiert" if self.client.info.local else "Hochgeladen", up.kind, self._target(up.src, up.relpath))

    def _upload(self, group: list[_Upload]) -> None:
        remote_dir = self._target(group[0].src, group[0].relpath).rsplit("/", 1)[0]
        group = self._keep_old(group, remote_dir)
        if not group:
            return
        for up in _upload_group(self.client, group, remote_dir, self._uploaded, self.log):
            try:
                _upload(self.client, up.local, remote_dir, self.log)
                self._uploaded(up)
            except CloudError as exc:
                self.fail(self._target(up.src, up.relpath), exc)

    def _had_backup(self, src: Source) -> bool:
        root = cloud_root(self.cfg, src)
        if root not in self.roots:
            self.roots[root] = self.client.exists(root)
        return self.roots[root]

    def _in_cloud(self, src: Source, remote_dir: str) -> dict[str, Node]:
        """Vorhandene Dateien des Ordners. Beim Erstupload gibt es nichts aufzulisten."""
        if self._had_backup(src) and remote_dir not in self.present:
            found: dict[str, Node] = {}

            def step() -> None:
                found.update({self.client.info.fold(n.name): n for n in self.client.nodes(remote_dir)
                              if n.kind != "folder" and n.name is not None})

            try:
                _retry(step, self.log, remote_dir)
            except NotFoundError:
                pass
            self.present[remote_dir] = found
        return self.present.get(remote_dir, {})

    def _keep_old(self, group: list[_Upload], remote_dir: str) -> list[_Upload]:
        """Bringt alte Fassungen ins Archiv. Liefert, was danach hochgeladen werden darf."""
        try:
            present = self._in_cloud(group[0].src, remote_dir)
        except CloudError as exc:
            for up in group:
                self.fail(self._target(up.src, up.relpath), exc)
            return []
        ready, replaced = [], {}
        for up in group:
            node = present.get(self.client.info.fold(up.local.name))
            try:
                if node and self._same_content(up, node):
                    self.db.upsert_file(index_key(self.cfg, up.src), up.relpath, up.stat)
                    self.log.info("Schon vorhanden: %s", self._target(up.src, up.relpath))
                elif node and self._already_kept(up, node):
                    up.kind = "changed"
                    ready.append(up)
                elif node:
                    replaced[node.uid] = up, node
                else:
                    ready.append(up)
            except (OSError, CloudError) as exc:
                self.fail(self._target(up.src, up.relpath), exc)
        if not replaced:
            return ready

        archive = self._archive_path(group[0].src, group[0].relpath).rsplit("/", 1)[0]
        paths = {uid: f"{remote_dir}/{node.name}" for uid, (_, node) in replaced.items()}
        try:
            failed = self.client.archive_many(paths, archive)
        except CloudError as exc:
            failed = {uid: str(exc) for uid in replaced}
        # Zuerst die umgezogenen eintragen: Ein Fehler kann den Lauf beenden, und sie wären sonst nirgends verzeichnet.
        for uid, (up, node) in sorted(replaced.items(), key=lambda item: item[0] in failed):
            if uid in failed:
                # Ohne Archiv ginge die alte Fassung verloren.
                self.fail(paths[uid], f"alte Fassung nicht gesichert: {failed[uid]}")
                continue
            modified = datetime.fromtimestamp(node.mtime, timezone.utc).isoformat() if node.mtime else ""
            # Schon jetzt eintragen: Kommt der Upload an, aber keine Bestätigung, fehlte sie sonst in der Liste.
            self._add_version(up.src, up.relpath, "changed", node.size, node.sha1, modified,
                              f"{archive}/{node.name}")
            up.kind = "changed"
            ready.append(up)
        return ready

    def _same_content(self, up: _Upload, node: Node) -> bool:
        if node.size != up.stat.size:
            return False
        if not self.client.info.checksums:
            # Die Cloud nennt nur ganze Sekunden. Passt dort auch die Fassung von vorher, gilt sie als die alte.
            old = up.before
            return _same_second(node, up.stat) and not (old and old.size == node.size and _same_second(node, old))
        return bool(node.sha1) and file_sha1(up.local) == node.sha1

    # --- Aufräumen

    def _cleanup(self, src: Source) -> None:
        roots, known = self.cfg.roots(src.cloud), {}  # Ordner des Jobs im Archiv -> Läufe, deren Fassungen der Index kennt
        for version in self.db.versions_below(src.id, ""):
            run = version.archive_path.rsplit("/", version.relpath.count("/") + 1)[0]
            known.setdefault(run.rsplit("/", 1)[0], set()).add(run)
        current = {f"{root.rstrip('/')}/{src.remote_path.strip('/')}" for root in (roots.archive, roots.deleted)}
        for folder in sorted(known.keys() | (current if src.keep_days else set())):
            try:
                try:
                    nodes = self.client.nodes(folder)
                except NotFoundError:
                    if folder in known:
                        self._forget_versions(src, folder)
                    continue
                # An einem früheren Ort des Archivs gehört dem Job nur, was der Index kennt.
                self._clean_folder(src, folder, nodes, None if folder in current else known[folder])
            except CloudError as exc:
                self.log.warning("Archiv-Aufräumen übersprungen: %s", exc)

    def _clean_folder(self, src: Source, folder: str, nodes: list[Node], own: set[str] | None) -> None:
        cutoff = self.now - timedelta(days=src.keep_days)
        for node in nodes:
            path = f"{folder}/{node.name}"
            try:
                moment = datetime.strptime(node.name or "", ARCHIVE_FORMAT)
            except ValueError:
                continue
            if src.keep_days and node.kind == "folder" and moment < cutoff and (own is None or path in own):
                self.client.trash(path)
                self.db.drop_versions(src.id, path)
                self.log.info("Alte Versionen %s: %s", "endgültig gelöscht" if self.client.info.local
                              else "in den Papierkorb verschoben", path)

    def _forget_versions(self, src: Source, folder: str) -> None:
        """Den Ordner hat jemand von Hand gelöscht. Fehlte auch das Backup selbst, ist es eher ein anderes Konto."""
        if self._had_backup(src):
            self.db.drop_versions(src.id, folder)
            self.log.info("Alte Versionen gibt es dort nicht mehr, sie stehen nicht länger in der Liste: %s", folder)


def _amount(size: int) -> str:
    value, units = float(size), iter(("Byte", "KB", "MB", "GB", "TB"))
    unit = next(units)
    while value >= 1000 and unit != "TB":
        value, unit = value / 1000, next(units)
    return f"{value:.1f}".removesuffix(".0").replace(".", ",") + f" {unit}"


def _same_second(node: Node, stat: FileStat) -> bool:
    return abs(node.mtime - stat.mtime_ns / 1e9) <= 1


def _upload_group(client: Cloud, group: list[_Upload], remote_dir: str,
                  uploaded: Callable[[_Upload], None], log: logging.Logger) -> list[_Upload]:
    """Lädt die Gruppe in einem Aufruf hoch und liefert, was noch einzeln versucht werden muss."""
    if len(group) == 1:
        return group
    try:
        client.ensure_folder(remote_dir)
        failures = client.upload_many([up.local for up in group], remote_dir)
    except CloudError as exc:
        log.warning("Gruppe in %s fehlgeschlagen, versuche es einzeln: %s", remote_dir, exc)
        return group
    for up in group:
        if up.local.name not in failures:
            uploaded(up)
    return [up for up in group if up.local.name in failures]


def _retry(fn: Callable[[], None], log: logging.Logger, what: str) -> None:
    for attempt in range(1, RETRIES + 1):
        try:
            return fn()
        except (AuthError, NotFoundError, TargetProblem, UnsupportedNameError):
            raise
        except CloudError as exc:
            log.warning("Versuch %d/%d für %s fehlgeschlagen: %s", attempt, RETRIES, what, exc)
            if attempt == RETRIES:
                raise
            time.sleep(RETRY_SLEEP * attempt)


def _upload(client: Cloud, local: Path, remote_dir: str, log: logging.Logger) -> None:
    def step() -> None:
        client.ensure_folder(remote_dir)
        client.upload(local, remote_dir)

    _retry(step, log, str(local))


def _archive(client: Cloud, remote_file: str, target_dir: str, log: logging.Logger) -> bool:
    """Verschiebt eine Datei ins Archiv. False, wenn es sie in der Cloud nicht mehr gibt."""
    if not client.exists(remote_file):
        log.warning("Im Ziel schon nicht mehr vorhanden: %s", remote_file)
        return False

    def step() -> None:
        client.ensure_folder(target_dir)
        client.move(remote_file, target_dir)

    try:
        _retry(step, log, remote_file)
    except CloudError:
        if client.exists(remote_file) or not client.exists(f"{target_dir}/{remote_file.rsplit('/', 1)[1]}"):
            raise  # sonst hat das Verschieben geklappt, nur die Bestätigung fehlte
    return True
