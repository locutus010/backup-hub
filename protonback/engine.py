from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from protonback.config import Config, Source
from protonback.db import Database
from protonback.diff import ARCHIVE_FORMAT, FileStat, archive_dir, compute_diff, file_sha1, scan_source
from protonback.proton import (AuthError, NotFoundError, ProtonClient, ProtonError, UnsupportedNameError,
                               literal_path)

RETRIES = 3
RETRY_SLEEP = 2.0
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


class Cancelled(Exception):
    """Wirft on_progress, um den Lauf vor dem nächsten Schritt anzuhalten."""


def is_mounted(path: str) -> bool:
    root = os.environ.get("PROTONBACK_NAS_ROOT")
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
        if not os.path.isdir(src.local_path):
            return f"Quelle fehlt: {src.local_path}"
        if src.require_mount and not is_mounted(src.local_path):
            return f"Mount fehlt: {src.local_path}"
    return None


def _preflight(cfg: Config, client: ProtonClient) -> str | None:
    problem = _check_sources(cfg)
    if problem:
        return problem
    try:
        if not client.check_session():
            return "Proton-Anmeldung abgelaufen — bitte neu anmelden."
    except ProtonError as exc:
        return f"Proton nicht erreichbar: {exc}"
    return None


def _printable(text: str) -> str:
    """Macht Dateinamen anzeigbar, die kein gültiges UTF-8 sind."""
    return text.encode("utf-8", "backslashreplace").decode()


def remote_path(root: str, src: Source, relpath: str) -> str:
    return "/".join([root.rstrip("/"), src.remote_path.strip("/"), relpath])


def index_key(cfg: Config, src: Source) -> str:
    """Der Index gilt für ein Cloud-Ziel: Ein neuer Cloud-Pfad bekommt eine vollständige Sicherung."""
    return remote_path(cfg.remote_root, src, "").rstrip("/")


@dataclass
class _Upload:
    src: Source
    kind: str  # "new" oder "changed", zugleich der Zähler in RunResult
    relpath: str
    stat: FileStat

    @property
    def local(self) -> Path:
        return Path(self.src.local_path) / self.relpath


def _name_problem(up: _Upload) -> str | None:
    try:
        up.relpath.encode()
        literal_path(up.local)
    except UnicodeEncodeError:
        return "Dateiname ist kein gültiges UTF-8"
    except UnsupportedNameError as exc:
        return str(exc)
    return None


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


def run_backup(cfg: Config, db: Database, client: ProtonClient, log: logging.Logger,
               on_progress: Callable[[Progress], None] | None = None,
               now: datetime | None = None, *, dry_run: bool = False) -> RunResult:
    problem = _preflight(cfg, client)
    if problem:
        return RunResult("failed", problem)

    deletions: list[_Gone] = []
    uploads: list[_Upload] = []
    for src in cfg.sources:
        try:
            local = scan_source(Path(src.local_path))
        except OSError as exc:
            return RunResult("failed", f"Quelle nicht lesbar: {exc}")
        indexed = db.entries(index_key(cfg, src))
        if indexed and not local:
            return RunResult("failed", f"Quelle ist leer, Abbruch zur Sicherheit: {src.local_path}")
        d = compute_diff(local, indexed)
        deletions += [_Gone(src, rp, indexed[rp].size) for rp in d.deleted]
        uploads += [_Upload(src, "new", rp, local[rp]) for rp in d.new]
        uploads += [_Upload(src, "changed", rp, local[rp]) for rp in d.changed]
    problem = _check_sources(cfg)
    if problem:
        return RunResult("failed", problem)

    if dry_run:
        words = {"new": "hochladen", "changed": "neue Version"}
        planned = [("ins Archiv", g.relpath) for g in deletions] + [(words[u.kind], u.relpath) for u in uploads]
        for action, rp in planned:
            log.info("%s: %s", action, _printable(rp))
        return RunResult(message=f"Probelauf: {len(planned)} Aktion(en), nichts geändert.",
                         planned=[(action, _printable(rp)) for action, rp in planned])
    return _Run(cfg, db, client, log, on_progress, now or datetime.now()).execute(deletions, uploads)


@dataclass
class _Gone:
    src: Source
    relpath: str
    size: int


class _Stop(Exception):
    """Der ganze Lauf endet; Status und Meldung stehen im Ergebnis."""


class _Run:
    def __init__(self, cfg: Config, db: Database, client: ProtonClient, log: logging.Logger,
                 on_progress: Callable[[Progress], None] | None, now: datetime):
        self.cfg, self.db, self.client, self.log, self.now = cfg, db, client, log, now
        self.on_progress = on_progress
        self.result = RunResult()
        self.total = self.done = 0
        self.present: dict[str, dict[str, dict]] = {}  # Cloud-Ordner -> Name -> Datei
        self.roots: dict[str, bool] = {}  # gibt es den Cloud-Ordner des Jobs schon?

    def execute(self, deletions: list[_Gone], uploads: list[_Upload]) -> RunResult:
        self.total = len(deletions) + len(uploads)
        self.log.info("Lauf startet: %d Aufgabe(n)", self.total)
        try:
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
        return self.result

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
        return remote_path(self.cfg.remote_root, src, relpath)

    def _archive_path(self, src: Source, relpath: str) -> str:
        return f"{archive_dir(self.cfg.archive_root, src.remote_path, self.now)}/{relpath}"

    def _add_version(self, src: Source, relpath: str, kind: str, size: int, sha1: str = "", modified: str = "") -> None:
        saved_at = self.db.uploaded_at(index_key(self.cfg, src), relpath) or modified
        self.db.add_version(src.id, relpath, saved_at=saved_at, size=size, kind=kind, sha1=sha1,
                            replaced_at=self.now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                            archive_path=self._archive_path(src, relpath))

    def _already_kept(self, up: _Upload, revision: dict) -> bool:
        """Liegt genau diese Fassung nach einem gescheiterten Upload schon im Archiv?"""
        sha1 = (revision.get("claimedDigests") or {}).get("sha1")
        newest = next(iter(self.db.versions(up.src.id, up.relpath)), None)
        uploaded_at = self.db.uploaded_at(index_key(self.cfg, up.src), up.relpath)
        # Eine ältere Kopie gleichen Inhalts zählt nicht, sie würde zu früh aufgeräumt.
        return bool(sha1 and newest and uploaded_at and newest.sha1 == sha1 and newest.replaced_at >= uploaded_at)

    # --- Gelöschtes

    def _delete(self, gone: _Gone) -> None:
        target, archived = self._target(gone.src, gone.relpath), self._archive_path(gone.src, gone.relpath)
        key = index_key(self.cfg, gone.src)
        try:
            moved = _archive(self.client, target, archived.rsplit("/", 1)[0], self.log)
        except ProtonError as exc:
            return self.fail(target, exc)
        if moved:
            self._add_version(gone.src, gone.relpath, "deleted", gone.size)
        self.db.remove_file(key, gone.relpath)
        self.result.deleted += 1
        self.log.info("Archiviert: %s", target)

    # --- Neues und Geändertes

    def _uploadable(self, uploads: list[_Upload]) -> list[_Upload]:
        possible = []
        for up in uploads:
            reason = _name_problem(up)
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
        self.log.info("Hochgeladen (%s): %s", up.kind, self._target(up.src, up.relpath))

    def _upload(self, group: list[_Upload]) -> None:
        remote_dir = self._target(group[0].src, group[0].relpath).rsplit("/", 1)[0]
        group = self._keep_old(group, remote_dir)
        if not group:
            return
        for up in _upload_group(self.client, group, remote_dir, self._uploaded, self.log):
            try:
                _upload(self.client, up.local, remote_dir, self.log)
                self._uploaded(up)
            except ProtonError as exc:
                self.fail(self._target(up.src, up.relpath), exc)

    def _in_cloud(self, src: Source, remote_dir: str) -> dict[str, dict]:
        """Vorhandene Dateien des Ordners. Beim Erstupload gibt es nichts aufzulisten."""
        root = index_key(self.cfg, src)
        if root not in self.roots:
            self.roots[root] = self.client.exists(root)
        if self.roots[root] and remote_dir not in self.present:
            found: dict[str, dict] = {}

            def step() -> None:
                found.update({n["name"]["value"]: n for n in self.client.nodes(remote_dir)
                              if n.get("type") == "file" and n.get("name", {}).get("ok")})

            try:
                _retry(step, self.log, remote_dir)
            except NotFoundError:
                pass
            self.present[remote_dir] = found
        return self.present.get(remote_dir, {})

    def _keep_old(self, group: list[_Upload], remote_dir: str) -> list[_Upload]:
        """Kopiert alte Fassungen ins Archiv. Liefert, was danach hochgeladen werden darf."""
        try:
            present = self._in_cloud(group[0].src, remote_dir)
        except ProtonError as exc:
            for up in group:
                self.fail(self._target(up.src, up.relpath), exc)
            return []
        ready, replaced = [], {}
        for up in group:
            node = present.get(up.local.name)
            try:
                if node and _same_content(up, node):
                    self.db.upsert_file(index_key(self.cfg, up.src), up.relpath, up.stat)
                    self.log.info("Unverändert in der Cloud: %s", self._target(up.src, up.relpath))
                elif node and self._already_kept(up, node.get("activeRevision") or {}):
                    up.kind = "changed"
                    ready.append(up)
                elif node:
                    replaced[node["uid"]] = up
                else:
                    ready.append(up)
            except OSError as exc:
                self.fail(self._target(up.src, up.relpath), exc)
        if not replaced:
            return ready

        archive = self._archive_path(group[0].src, group[0].relpath).rsplit("/", 1)[0]
        paths = {uid: f"{remote_dir}/{up.local.name}" for uid, up in replaced.items()}
        try:
            self.client.ensure_folder(archive)
            failed = self.client.copy_many(paths, archive)
        except ProtonError as exc:
            failed = {uid: str(exc) for uid in replaced}
        for uid, up in replaced.items():
            if uid in failed:
                # Ohne Kopie ginge die alte Fassung verloren.
                self.fail(paths[uid], f"alte Fassung nicht gesichert: {failed[uid]}")
                continue
            revision = present[up.local.name].get("activeRevision") or {}
            # Schon jetzt eintragen: Kommt der Upload an, aber keine Bestätigung, fehlte sie sonst in der Liste.
            self._add_version(up.src, up.relpath, "changed", int(revision.get("claimedSize") or 0),
                              (revision.get("claimedDigests") or {}).get("sha1") or "",
                              revision.get("claimedModificationTime") or "")
            up.kind = "changed"
            ready.append(up)
        return ready

    # --- Aufräumen

    def _cleanup(self, src: Source) -> None:
        if src.keep_days == 0:
            return
        cutoff = self.now - timedelta(days=src.keep_days)
        try:
            for entry in self.client.list(f"{self.cfg.archive_root.rstrip('/')}/{src.remote_path.strip('/')}"):
                try:
                    moment = datetime.strptime(entry.name, ARCHIVE_FORMAT)
                except ValueError:
                    continue
                if entry.is_dir and moment < cutoff:
                    self.client.trash(entry.path)
                    self.db.drop_versions(src.id, entry.path)
                    self.log.info("Alte Versionen in den Papierkorb verschoben: %s", entry.path)
        except NotFoundError:
            pass
        except ProtonError as exc:
            self.log.warning("Archiv-Aufräumen übersprungen: %s", exc)


def _same_content(up: _Upload, node: dict) -> bool:
    revision = node.get("activeRevision") or {}
    sha1 = (revision.get("claimedDigests") or {}).get("sha1")
    return bool(sha1) and revision.get("claimedSize") == up.stat.size and file_sha1(up.local) == sha1


def _upload_group(client: ProtonClient, group: list[_Upload], remote_dir: str,
                  uploaded: Callable[[_Upload], None], log: logging.Logger) -> list[_Upload]:
    """Lädt die Gruppe in einem Aufruf hoch und liefert, was noch einzeln versucht werden muss."""
    if len(group) == 1:
        return group
    try:
        client.ensure_folder(remote_dir)
        failures = client.upload_many([up.local for up in group], remote_dir)
    except ProtonError as exc:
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
        except (AuthError, NotFoundError, UnsupportedNameError):
            raise
        except ProtonError as exc:
            log.warning("Versuch %d/%d für %s fehlgeschlagen: %s", attempt, RETRIES, what, exc)
            if attempt == RETRIES:
                raise
            time.sleep(RETRY_SLEEP * attempt)


def _upload(client: ProtonClient, local: Path, remote_dir: str, log: logging.Logger) -> None:
    def step() -> None:
        client.ensure_folder(remote_dir)
        client.upload(local, remote_dir)

    _retry(step, log, str(local))


def _archive(client: ProtonClient, remote_file: str, target_dir: str, log: logging.Logger) -> bool:
    """Verschiebt eine Datei ins Archiv. False, wenn es sie in der Cloud nicht mehr gibt."""
    if not client.exists(remote_file):
        log.warning("In der Cloud schon nicht mehr vorhanden: %s", remote_file)
        return False

    def step() -> None:
        client.ensure_folder(target_dir)
        client.move(remote_file, target_dir)

    try:
        _retry(step, log, remote_file)
    except ProtonError:
        if client.exists(remote_file) or not client.exists(f"{target_dir}/{remote_file.rsplit('/', 1)[1]}"):
            raise  # sonst hat das Verschieben geklappt, nur die Bestätigung fehlte
    return True
