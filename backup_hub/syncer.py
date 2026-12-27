"""Sync in beide Richtungen: erst alles planen und prüfen, dann ausführen."""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from backup_hub import engine
from backup_hub.cloud import Cancelled, Cloud, CloudError, NotFoundError
from backup_hub.config import Config, SyncPair
from backup_hub.db import Database, SyncState
from backup_hub.diff import ARCHIVE_FORMAT, WORK_DIR, FileStat, file_sha1
from backup_hub.engine import Progress
from backup_hub.reconcile import Action, Base, decide
from backup_hub.trees import LocalFile, RemoteFile, Tree, mark_case_twins, nfc, scan_local, walk_remote

MAX_DELETES = 50
MAX_DELETE_SHARE = 0.2
SHARE_FROM = 10  # darunter zählt der Anteil nicht, sonst stoppen kleine Ordner ständig
ORDER = (Action.CONFLICT, Action.UPLOAD, Action.DOWNLOAD, Action.TRASH_LOCAL, Action.TRASH_REMOTE)
DELETIONS = (Action.TRASH_LOCAL, Action.TRASH_REMOTE)


@dataclass
class SyncResult:
    status: str = "ok"
    message: str = ""
    uploaded: int = 0
    downloaded: int = 0
    deleted_local: int = 0
    deleted_remote: int = 0
    conflicts: int = 0
    failed: int = 0
    planned: list[tuple[str, str]] = field(default_factory=list)  # Probelauf: alles; Notbremse: die Löschungen
    blocked: bool = False  # die Notbremse hat ausgelöst


class _Stop(Exception):
    """Der ganze Lauf endet; der Text wird zur Meldung."""


def pair_key(pair: SyncPair) -> str:
    return engine.state_key(pair.cloud, f"{os.path.normpath(pair.local_path)}|{pair.remote_path.rstrip('/')}")


def _device(path: Path) -> int:
    return path.stat().st_dev


def _parents(key: str) -> list[str]:
    """Alle Ordner über einem Schlüssel, die Wurzel ist ""."""
    parts = key.split("/")[:-1]
    return [""] + ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


@dataclass
class _Plan:
    pair: SyncPair
    key: str
    root: Path
    cloud: str
    local: Tree[LocalFile]
    remote: Tree[RemoteFile]
    base: dict[str, SyncState]
    base_folders: set[str]
    device: int  # Datenträger beim Auflisten
    actions: dict[Action, list[str]] = field(default_factory=lambda: defaultdict(list))
    sha1: dict[str, str] = field(default_factory=dict)  # bereits berechnete lokale Prüfsummen
    touched: list[str] = field(default_factory=list)  # gleicher Inhalt, nur neue Änderungszeit
    unreadable: dict[str, str] = field(default_factory=dict)

    @property
    def work(self) -> Path:
        return self.root / WORK_DIR

    def listed(self, actions: tuple[Action, ...]) -> list[tuple[str, str]]:
        return [(action.value, name) for action in actions for name in self.actions[action]]

    def hidden_in_cloud(self, key: str) -> bool:
        """Könnte in der Cloud da sein, nur mit unlesbarem Namen."""
        return any(folder in self.remote.no_delete for folder in _parents(key))


def run_sync(cfg: Config, db: Database, client: Cloud, log: logging.Logger, *,
             dry_run: bool = False, force: bool = False,
             on_progress: Callable[[Progress], None] | None = None,
             now: datetime | None = None, approved: set[tuple[str, str]] | None = None) -> SyncResult:
    """approved: Löschungen (Aktion, Pfad), die der Nutzer gesehen und freigegeben hat."""
    run = _Run(cfg, db, client, log, on_progress, now or datetime.now())
    try:
        run.connect()
        plans = [_plan(pair, db, client, log) for pair in cfg.sync]
        problem = engine._check_sources(run.folders)
        if problem:  # ein NAS, das beim Auflisten verschwand, darf nicht als leer gelten
            raise _Stop(problem)
        allowed = approved or set()
        blocked = [p for p in plans if not force and _brake(p) and not set(p.listed(DELETIONS)) <= allowed]
        if dry_run or blocked:
            for plan in plans if dry_run else blocked:
                _announce(plan, log)
        if dry_run:
            run.result.planned = [item for p in plans for item in p.listed(ORDER)]
        if blocked:
            run.result.blocked = True
            run.result.planned = run.result.planned or [item for p in blocked for item in p.listed(DELETIONS)]
            what = ", ".join(f"{p.pair.name}: {len(p.listed(DELETIONS))} von {len(p.base)}" for p in blocked)
            raise _Stop(f"Notbremse, zu viele Löschungen ({what}). "
                        "Prüfe die Liste und gib sie frei, im Terminal mit --force.")
        if dry_run:
            run.result.message = f"Probelauf: {len(run.result.planned)} Aktion(en), nichts geändert."
            return run.result
        run.execute(plans)
    except Cancelled:
        run.result.status, run.result.message = "stopped", "Angehalten."
        return run.result
    except _Stop as stop:
        run.result.status, run.result.message = "failed", str(stop)
        return run.result
    result, notes = run.result, []
    if result.conflicts:
        notes.append(f"{result.conflicts} Konflikt(e), beide Fassungen behalten.")
    if result.failed:
        result.status = "ok_with_errors"
        notes.append(f"{result.failed} Aktion(en) fehlgeschlagen — nächster Lauf versucht es erneut.")
    result.message = " ".join(notes)
    return result


def _plan(pair: SyncPair, db: Database, client: Cloud, log: logging.Logger) -> _Plan:
    """Vergleicht beide Seiten mit dem gemerkten Stand. Ändert nichts."""
    key, root, cloud = pair_key(pair), Path(os.path.normpath(pair.local_path)), pair.remote_path.rstrip("/")
    base, base_folders = db.sync_entries(key), db.sync_folders(key)
    if (root / WORK_DIR).is_symlink():
        raise _Stop(f"{root / WORK_DIR} darf kein Symlink sein.")
    try:
        device = _device(root)
        local = scan_local(root)
    except OSError as exc:
        raise _Stop(f"NAS-Ordner nicht lesbar: {exc}")
    try:
        remote = walk_remote(client, cloud)
    except CloudError as exc:
        raise _Stop(f"Cloud-Ordner {cloud} nicht vollständig aufgelistet: {exc}")
    if base and remote is None:
        raise _Stop(f"Cloud-Ordner fehlt, Abbruch zur Sicherheit: {cloud}")
    remote = remote or Tree()
    if base and bool(local.files) != bool(remote.files):
        raise _Stop(f"Eine Seite ist leer, Abbruch zur Sicherheit: {root if not local.files else cloud}")

    for clash in (local.files.keys() & remote.folders.keys()) | (local.folders.keys() & remote.files.keys()):
        local.unclear.add(clash)
        local.notes.append(f"Auf einer Seite Datei, auf der anderen Ordner: {clash}")
    if client.info.folds_case:
        mark_case_twins(local, remote, client.info.label)
    for note in local.notes + remote.notes:
        log.warning("%s: ausgelassen — %s", pair.name, engine._printable(note))

    plan = _Plan(pair, key, root, cloud, local, remote, base, base_folders, device)
    for name in sorted(local.files.keys() | remote.files.keys() | base.keys()):
        if not (local.is_unclear(name) or remote.is_unclear(name)):
            try:
                _compare(plan, name, client)
            except OSError as exc:
                plan.unreadable[name] = str(exc)
            except CloudError as exc:
                raise _Stop(f"Vergleich mit der Cloud gescheitert: {exc}")
    return plan


def _compare(plan: _Plan, name: str, client: Cloud) -> None:
    here, there, state = plan.local.files.get(name), plan.remote.files.get(name), plan.base.get(name)
    sha1 = None
    if here:
        if state and (here.size, here.mtime_ns) == (state.size, state.mtime_ns):
            sha1 = state.sha1
        elif state or there:
            sha1 = plan.sha1[name] = file_sha1(plan.root / here.path)
        else:
            sha1 = "neu"  # nur hier vorhanden; gerechnet wird erst beim Hochladen
    cloud_sha1 = there.sha1 if there else None
    unchanged = state and there and state.remote_mark == there.mark
    if here and there and not there.sha1 and here.size == there.size and not unchanged:
        cloud_sha1 = _downloaded_sha1(client, f"{plan.cloud}/{there.path}")
    action = decide(sha1, cloud_sha1, there.mark if there else None,
                    Base(state.sha1, state.remote_mark) if state else None)
    if action is Action.TRASH_LOCAL and plan.hidden_in_cloud(name):
        return
    if action:
        plan.actions[action].append(name)
    elif name in plan.sha1:
        plan.touched.append(name)


def _downloaded_sha1(client: Cloud, cloud_path: str) -> str:
    client.check_cancelled()  # beim ersten Abgleich können das sehr viele Dateien sein
    with tempfile.TemporaryDirectory(prefix="backup-hub-") as folder:
        client.download_many([cloud_path], Path(folder))
        return file_sha1(next(Path(folder).iterdir()))


def _brake(plan: _Plan) -> bool:
    count = len(plan.listed(DELETIONS))
    return count > MAX_DELETES or (count > SHARE_FROM and count > MAX_DELETE_SHARE * len(plan.base))


def _announce(plan: _Plan, log: logging.Logger) -> None:
    for action, name in plan.listed(ORDER):
        log.info("%s: %s: %s", plan.pair.name, action, name)


class _Run:
    def __init__(self, cfg: Config, db: Database, client: Cloud, log: logging.Logger,
                 on_progress: Callable[[Progress], None] | None, now: datetime):
        self.cfg, self.db, self.client, self.log, self.now = cfg, db, client, log, now
        self.on_progress = on_progress
        self.folders = replace(cfg, sources=cfg.sync)  # in der Form, die der Preflight des Backups erwartet
        self.result = SyncResult()
        self.total = self.done = 0

    def connect(self) -> None:
        self._stop_on(engine._connect(self.folders, self.client, self.log, self.on_progress))

    def preflight(self) -> None:
        self._stop_on(engine._preflight(self.folders, self.client))

    @staticmethod
    def _stop_on(problem: str | None) -> None:
        if problem:
            raise _Stop(problem)

    def fail(self, plan: _Plan, name: str, reason: object) -> None:
        self.log.error("%s: fehlgeschlagen: %s (%s)", plan.pair.name, name, reason)
        self.result.failed += 1
        self.preflight()  # Netz, Anmeldung oder NAS weg: nicht jede weitere Datei versuchen

    def progress(self, current: str = "") -> None:
        if self.on_progress:
            self.on_progress(Progress(self.total, self.done, current))

    def execute(self, plans: list[_Plan]) -> None:
        self.total = sum(len(p.actions[a]) for p in plans for a in ORDER)
        self.log.info("Sync startet: %d Aktion(en)", self.total)
        for plan in plans:
            tmp = plan.work / "tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            try:
                self._pair(plan)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        self.progress()

    def _pair(self, plan: _Plan) -> None:
        for name, reason in plan.unreadable.items():
            self.fail(plan, name, reason)
        for name in plan.actions[Action.FORGET]:
            self.db.sync_drop(plan.key, name)
        for name in plan.actions[Action.RECORD] + plan.touched:
            there = plan.remote.files[name]
            self._remember(plan, name, plan.local.files[name], plan.sha1.get(name) or there.sha1, there.mark)
        for name in plan.actions[Action.CONFLICT]:
            self.progress(name)
            self._guard(plan, name, lambda: self._conflict(plan, name))
            self.done += 1
        self._uploads(plan)
        self._downloads(plan)
        for name in plan.actions[Action.TRASH_LOCAL]:
            self.progress(name)
            self._guard(plan, name, lambda: self._trash_local(plan, name))
            self.done += 1
        self._trash_remote(plan)
        self._folders(plan)
        self._empty_old_trash(plan)

    def _guard(self, plan: _Plan, name: str, step: Callable[[], None]) -> None:
        try:
            step()
        except (OSError, CloudError) as exc:
            self.fail(plan, name, exc)

    def _remember(self, plan: _Plan, name: str, stat: LocalFile | FileStat, sha1: str, mark: str) -> None:
        self.db.sync_put(plan.key, name, SyncState(stat.size, stat.mtime_ns, sha1, mark))

    # --- Hochladen

    def _cloud_place(self, plan: _Plan, name: str) -> str:
        there = plan.remote.files.get(name)
        return f"{plan.cloud}/{there.path if there else plan.remote.place(name)}"

    def _uploads(self, plan: _Plan) -> None:
        names = {}
        special = []
        for name in plan.actions[Action.UPLOAD]:
            here = plan.local.files[name]
            up = engine._Upload(plan.pair, "uploaded", here.path, FileStat(here.size, here.mtime_ns))
            there = plan.remote.files.get(name)
            problem = engine._name_problem(self.client, up)
            if problem:
                self.done += 1
                self.fail(plan, name, problem)
            elif there and Path(there.path).name != Path(here.path).name:
                special.append(name)  # gleicher Name in anderer Unicode-Form
            else:
                names[here.path] = (name, up)
        for group in engine._groups([up for _, up in names.values()]):
            self.progress(group[0].relpath)
            sha1, readable = {}, []
            for up in group:
                name = names[up.relpath][0]
                try:
                    sha1[up.relpath] = plan.sha1.get(name) or file_sha1(up.local)
                    readable.append(up)
                except OSError as exc:
                    self.fail(plan, name, exc)

            folder = self._cloud_place(plan, names[readable[0].relpath][0]).rsplit("/", 1)[0] if readable else ""

            def uploaded(up: engine._Upload) -> None:
                name = names[up.relpath][0]
                try:
                    mark = self.client.uploaded_mark(f"{folder}/{up.local.name}", up.stat.size, sha1[up.relpath])
                except CloudError as exc:  # nicht merken, dann vergleicht der nächste Lauf beide Seiten
                    return self.fail(plan, name, exc)
                self._remember(plan, name, up.stat, sha1[up.relpath], mark)
                self.result.uploaded += 1
                self.log.info("%s: hochgeladen: %s", plan.pair.name, name)

            if readable:
                for up in engine._upload_group(self.client, readable, folder, uploaded, self.log):
                    try:
                        engine._upload(self.client, up.local, folder, self.log)
                        uploaded(up)
                    except CloudError as exc:
                        self.fail(plan, names[up.relpath][0], exc)
            self.done += len(group)
        for name in special:
            self.progress(name)

            def step() -> None:
                self._send(plan, name, plan.local.files[name].path, self._cloud_place(plan, name))
                self.result.uploaded += 1
                self.log.info("%s: hochgeladen: %s", plan.pair.name, name)

            self._guard(plan, name, step)
            self.done += 1

    def _send(self, plan: _Plan, name: str, relpath: str, cloud_path: str) -> None:
        """Lädt eine einzelne Datei unter genau dem Namen aus cloud_path hoch."""
        source = plan.root / relpath
        st = source.lstat()
        sha1 = file_sha1(source)
        folder, _, cloud_name = cloud_path.rpartition("/")
        if source.name == cloud_name:
            engine._upload(self.client, source, folder, self.log)
        else:
            with self._staging(plan) as tmp:
                copy = Path(tmp) / cloud_name
                shutil.copy2(source, copy)
                engine._upload(self.client, copy, folder, self.log)
        mark = self.client.uploaded_mark(cloud_path, st.st_size, sha1)
        self._remember(plan, name, FileStat(st.st_size, st.st_mtime_ns), sha1, mark)

    # --- Herunterladen

    def _staging(self, plan: _Plan) -> tempfile.TemporaryDirectory:
        tmp = plan.work / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=tmp)

    def _downloads(self, plan: _Plan) -> None:
        folders = defaultdict(list)
        for name in plan.actions[Action.DOWNLOAD]:
            there = plan.remote.files[name]
            folders[there.path.rpartition("/")[0]].append((name, there))
        for entries in folders.values():
            group, size = [], 0
            for name, there in entries:
                if group and (len(group) >= engine.BATCH_FILES or size + there.size > engine.BATCH_BYTES):
                    self._download_group(plan, group)
                    group, size = [], 0
                group.append(name)
                size += there.size
            self._download_group(plan, group)

    def _download_group(self, plan: _Plan, group: list[str]) -> None:
        self.progress(group[0])
        rest = group
        if len(group) > 1:
            with self._staging(plan) as tmp:
                try:
                    self.client.download_many([self._cloud_place(plan, n) for n in group], Path(tmp))
                    rest = []
                except CloudError as exc:
                    self.log.warning("Gruppe fehlgeschlagen, versuche es einzeln: %s", exc)
                else:
                    for name in group:
                        self._guard(plan, name, lambda: self._downloaded(plan, name, Path(tmp)))
        for name in rest:
            self._guard(plan, name, lambda: self._download(plan, name))
        self.done += len(group)

    def _download(self, plan: _Plan, name: str) -> None:
        with self._staging(plan) as tmp:
            engine._retry(lambda: self.client.download_many([self._cloud_place(plan, name)], Path(tmp)), self.log, name)
            self._downloaded(plan, name, Path(tmp))

    def _downloaded(self, plan: _Plan, name: str, tmp: Path) -> None:
        here = plan.local.files.get(name)
        self._install(plan, name, tmp, here.path if here else plan.local.place(name), here)
        self.result.downloaded += 1
        self.log.info("%s: heruntergeladen: %s", plan.pair.name, name)

    def _install(self, plan: _Plan, name: str, tmp: Path, relpath: str, expected: LocalFile | None,
                 remember: bool = True) -> None:
        """Schiebt die geprüfte Datei an ihren Platz, wenn dort noch der erwartete Stand liegt."""
        there = plan.remote.files[name]
        source, target = tmp / Path(there.path).name, plan.root / relpath
        sha1 = file_sha1(source)
        if there.sha1 and sha1 != there.sha1:
            raise CloudError("Prüfsumme des Downloads stimmt nicht")
        os.utime(source, (there.mtime, there.mtime))
        self._still_mounted(plan)
        target.parent.mkdir(parents=True, exist_ok=True)
        self._expect(target, expected)
        if expected:
            shutil.copymode(target, source)
        os.replace(source, target)
        self._still_mounted(plan)
        if remember:
            st = target.lstat()
            self._remember(plan, name, FileStat(st.st_size, st.st_mtime_ns), sha1, there.mark)

    @staticmethod
    def _still_mounted(plan: _Plan) -> None:
        """Sonst landete der Download im leeren Mountpunkt und gälte später als auf dem NAS gelöscht."""
        if _device(plan.root) != plan.device:
            raise _Stop(f"NAS-Ordner wurde während des Laufs aus- oder umgehängt: {plan.root}")

    @staticmethod
    def _expect(path: Path, expected: LocalFile | None) -> None:
        if expected is None:
            if os.path.lexists(path):
                raise OSError("auf dem NAS inzwischen angelegt, bleibt unverändert")
            return
        st = path.lstat()
        if (st.st_size, st.st_mtime_ns) != (expected.size, expected.mtime_ns):
            raise OSError("auf dem NAS inzwischen geändert, bleibt unverändert")

    # --- Konflikte

    def _conflict(self, plan: _Plan, name: str) -> None:
        here, there = plan.local.files[name], plan.remote.files[name]
        copy_key, copy_path = self._conflict_name(plan, name, here.path)
        if there.mtime >= here.mtime_ns / 1e9:
            self._expect(plan.root / here.path, here)
            os.rename(plan.root / here.path, plan.root / copy_path)
            with self._staging(plan) as tmp:
                engine._retry(lambda: self.client.download_many([self._cloud_place(plan, name)], Path(tmp)),
                              self.log, name)
                self._install(plan, name, Path(tmp), here.path, None)
        else:
            with self._staging(plan) as tmp:
                engine._retry(lambda: self.client.download_many([self._cloud_place(plan, name)], Path(tmp)),
                              self.log, name)
                self._install(plan, name, Path(tmp), copy_path, None, remember=False)
            # Die Cloud-Fassung ist gesichert. Scheitert der Upload, folgt beim nächsten Mal nur er
            # und keine weitere Kopie. Die Größe -1 erzwingt, dass die lokale Datei neu gelesen wird.
            self._remember(plan, name, FileStat(-1, -1), file_sha1(plan.root / copy_path), there.mark)
            self._send(plan, name, here.path, self._cloud_place(plan, name))
        self.result.conflicts += 1
        self.log.warning("%s: Konflikt: %s — ältere Fassung liegt als %s daneben", plan.pair.name, name, copy_key)
        self._send(plan, copy_key, copy_path, f"{plan.cloud}/{plan.remote.place(copy_key)}")

    def _conflict_name(self, plan: _Plan, name: str, relpath: str) -> tuple[str, str]:
        folder, _, _ = name.rpartition("/")
        original = Path(relpath)
        fold = self.client.info.fold
        taken = {fold(k) for k in (*plan.local.files, *plan.local.folders, *plan.remote.files, *plan.remote.folders)}
        number = 1
        while True:
            extra = f" {number}" if number > 1 else ""
            path = original.with_name(f"{original.stem} (Konflikt {self.now:%Y-%m-%d}{extra}){original.suffix}")
            key = f"{folder}/{nfc(path.name)}" if folder else nfc(path.name)
            if fold(key) not in taken and not plan.local.is_unclear(key) and not plan.remote.is_unclear(key) \
                    and not os.path.lexists(plan.root / path):
                return key, path.as_posix()
            number += 1

    # --- Löschen

    def _trash_local(self, plan: _Plan, name: str) -> None:
        here = plan.local.files[name]
        source = plan.root / here.path
        self._expect(source, here)
        target = plan.work / "papierkorb" / self.now.strftime(ARCHIVE_FORMAT) / here.path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(source, target)
        self.db.sync_drop(plan.key, name)
        self.result.deleted_local += 1
        self.log.info("%s: auf dem NAS in den Papierkorb: %s", plan.pair.name, name)

    def _trash_remote(self, plan: _Plan) -> None:
        names = {plan.remote.files[n].uid: n for n in plan.actions[Action.TRASH_REMOTE]}
        if not names:
            return
        total = len(names)
        self.progress(next(iter(names.values())))
        # Viele Programme speichern über kurzes Löschen und Neuanlegen; der nächste Lauf lädt die Datei dann hoch.
        names = {uid: n for uid, n in names.items() if not os.path.lexists(plan.root / plan.local.place(n))}
        try:
            failed = self.client.trash_many({uid: self._cloud_place(plan, n) for uid, n in names.items()})
        except CloudError as exc:
            failed = {uid: str(exc) for uid in names}
        for uid, name in names.items():
            if uid not in failed:
                self.db.sync_drop(plan.key, name)
                self.result.deleted_remote += 1
                self.log.info("%s: in der Cloud in den Papierkorb: %s", plan.pair.name, name)
        self.done += total
        for uid, reason in failed.items():
            self.fail(plan, names[uid], reason)

    def _folders(self, plan: _Plan) -> None:
        """Gleicht Ordner an. Entfernt wird nur, was nach allen Dateiaktionen wirklich leer ist."""
        here, there = plan.local.folders, plan.remote.folders
        for name in sorted(here.keys() | there.keys() | plan.base_folders, key=lambda n: -n.count("/")):
            if plan.local.is_unclear(name) or plan.remote.is_unclear(name):
                continue
            known = name in plan.base_folders
            if name not in here and name not in there:
                self.db.sync_drop_folder(plan.key, name)
            elif known and name not in there and not plan.hidden_in_cloud(name):
                self._guard(plan, name, lambda: self._drop_local_folder(plan, name))
            elif known and name not in here and name in there:
                self._guard(plan, name, lambda: self._drop_cloud_folder(plan, name))
        for name in sorted(here.keys() | there.keys()):
            if plan.local.is_unclear(name) or plan.remote.is_unclear(name) or name in plan.base_folders:
                continue
            self._guard(plan, name, lambda: self._create_folder(plan, name))

    def _drop_local_folder(self, plan: _Plan, name: str) -> None:
        path = plan.root / plan.local.folders[name]
        if any(path.iterdir()):
            return  # inzwischen wieder benutzt, der Upload hat ihn in der Cloud neu angelegt
        path.rmdir()
        self.db.sync_drop_folder(plan.key, name)

    def _drop_cloud_folder(self, plan: _Plan, name: str) -> None:
        path = f"{plan.cloud}/{plan.remote.folders[name]}"
        try:
            if self.client.nodes(path):
                return
            self.client.trash(path)
        except NotFoundError:
            pass  # schon weg, Ziel erreicht
        self.db.sync_drop_folder(plan.key, name)

    def _create_folder(self, plan: _Plan, name: str) -> None:
        self._still_mounted(plan)
        if name not in plan.local.folders:
            (plan.root / plan.local.place(name)).mkdir(parents=True, exist_ok=True)
        if name not in plan.remote.folders:
            self.client.ensure_folder(f"{plan.cloud}/{plan.remote.place(name)}")
        self.db.sync_put_folder(plan.key, name)

    def _empty_old_trash(self, plan: _Plan) -> None:
        trash, seconds = plan.work / "papierkorb", plan.pair.trash_days * 86400
        # Eine negative Zahl kann nur von Hand in die Config geraten sein: lieber alles behalten als alles löschen.
        if seconds <= 0 or not trash.is_dir() or trash.is_symlink():
            return
        for folder in trash.iterdir():
            try:
                moment = datetime.strptime(folder.name, ARCHIVE_FORMAT)
            except ValueError:
                continue
            if folder.is_dir() and not folder.is_symlink() and (self.now - moment).total_seconds() > seconds:
                shutil.rmtree(folder, ignore_errors=True)
                self.log.info("%s: NAS-Papierkorb vom %s geleert", plan.pair.name, folder.name)
