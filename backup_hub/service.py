"""Plant Jobs und führt sie im Hintergrund aus: Jobs einer Art nacheinander, verschiedene Arten nebeneinander."""
from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from typing import Callable

from backup_hub import config, disks, schedule
from backup_hub.cloud import Cancelled
from backup_hub.config import Config, Folder, Job, Roots, Source, kind, nas_folders
from backup_hub.db import AlreadyRunning, Database, PlanState, RunLock, RunRow
from backup_hub.engine import Progress, index_key
from backup_hub.folders import arrange, entries
from backup_hub.disks import Disk
from backup_hub.providers import client_for
from backup_hub.runner import LOCKS, execute_job

RETRIES = 3
RETRY_AFTER = timedelta(minutes=10)
LOCKED_WAIT = timedelta(seconds=60)
DAYS = 14  # so weit zurück reicht der Verlauf je Job in der Übersicht
SHOWN = 500  # so viele Aktionen eines Probelaufs werden angezeigt

log = logging.getLogger("backup_hub.service")


class Busy(Exception):
    """Der Job läuft oder wartet schon, oder seine Platte fehlt."""


@dataclass
class _Order:
    job: str
    check: bool = False
    planned: bool = False  # vom Zeitplan ausgelöst, nur dann folgen weitere Versuche
    approved: set[tuple[str, str]] | None = None
    not_before: datetime | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    progress: Progress | None = None
    resume: bool = False  # nur der Dienst endet: beim nächsten Start weitermachen


def open_db() -> Database:
    return Database(config.state_dir() / "index.sqlite")


class Service:
    def __init__(self, *, clock: Callable[[], datetime] = datetime.now, tick_seconds: float = 30):
        self.clock, self.tick_seconds = clock, tick_seconds
        self._cond = threading.Condition(threading.RLock())
        self._waiting: dict[str, list[_Order]] = {mode: [] for mode in LOCKS}
        self._active: dict[str, _Order | None] = {mode: None for mode in LOCKS}
        self._checks: dict[str, dict] = {}
        self._errors: dict[str, str] = {}
        self._disks = disks.Watch()
        self._unplugged: set[str] = set()  # Platten, die seit dem letzten Planen einmal fehlten, egal wer es bemerkt hat
        self._has_disk_jobs = False
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []

    # --- Leben des Dienstes

    def start(self) -> None:
        self.close_stale_runs()
        self.tick()
        self._threads = [threading.Thread(target=self._work, args=(mode,), name=mode, daemon=True)
                         for mode in self._waiting]
        self._threads.append(threading.Thread(target=self._plan, name="planer", daemon=True))
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 110) -> None:
        """Hält laufende Jobs nach dem aktuellen Schritt an und wartet darauf."""
        self._stopping.set()
        with self._cond:
            for order in self._active.values():
                if order:
                    order.resume = not order.check and not order.cancel.is_set()
                    order.cancel.set()
            for orders in self._waiting.values():
                for order in orders:
                    if not order.check:
                        self._resume_later(order.job)
                orders.clear()
            self._cond.notify_all()
        end = datetime.now() + timedelta(seconds=timeout)
        for thread in self._threads:
            thread.join(max(0.0, (end - datetime.now()).total_seconds()))

    def _resume_later(self, job_id: str) -> None:
        with closing(open_db()) as db:
            state = db.plan_state(job_id)
            if state:
                db.put_plan_state(job_id, replace(state, next_at=self.clock().isoformat(timespec="seconds")))

    def close_stale_runs(self) -> None:
        """Läufe, die mit dem letzten Dienst untergingen, gelten nicht länger als laufend."""
        for mode, name in LOCKS.items():
            try:
                with RunLock(config.state_dir() / name), closing(open_db()) as db:
                    stale = [r.job for r in db.runs(limit=20) if r.status == "running" and r.mode == mode]
                    db.abort_stale_runs(mode)
                    for job_id in stale:
                        self._resume_later(job_id)
            except AlreadyRunning:
                pass  # ein Aufruf im Terminal läuft gerade

    # --- Zeitplan

    def _plan(self) -> None:
        while not self._stopping.wait(self.pause()):
            try:
                self.tick()
            except Exception:
                log.exception("Planer: unerwarteter Fehler")

    def pause(self) -> float:
        """Bis zum nächsten Planen. Eine Platte ist schnell ab- und wieder angesteckt, da lohnt öfteres Nachsehen."""
        return self.tick_seconds / 6 if self._has_disk_jobs else self.tick_seconds

    def _look(self, jobs: list[Job]) -> list[Disk]:
        used = {job.disk for job in jobs if job.cloud == "disk"}
        self._has_disk_jobs = bool(used)
        ready = self._disks.ready  # vorher fragen: Vor der ersten Antwort heißt „nicht da“ nur „noch unbekannt“
        seen = self._disks.look()
        if ready:
            with self._cond:
                self._unplugged |= used - {disk.id for disk in seen}
        return seen

    def tick(self) -> None:
        now = self.clock()
        try:
            cfg = load_config()
        except ValueError as exc:
            log.error("%s", exc)
            return
        seen = self._look(cfg.jobs)
        with self._cond, closing(open_db()) as db:
            for job in cfg.jobs:
                self._plan_job(db, job, now, _present(job, seen))
            self._unplugged -= {disk.id for disk in seen}
            self._cond.notify_all()

    def _plan_job(self, db: Database, job: Job, now: datetime, present: bool) -> None:
        state = db.plan_state(job.id)
        if state is None or state.schedule != job.schedule:
            state = PlanState(job.schedule, _next(job, now), 0)
            db.put_plan_state(job.id, state)
        if job.schedule == "connect" and job.disk in self._unplugged and not state.next_at:
            state = replace(state, next_at=now.isoformat(timespec="seconds"), retries=0)
            db.put_plan_state(job.id, state)
        if not present:
            return  # ein fälliger Job bleibt fällig, bis die Platte da ist
        if state.next_at and now >= datetime.fromisoformat(state.next_at):
            db.put_plan_state(job.id, replace(state, next_at=_next(job, now)))
            if not job.paused and not self._order(job.id):
                self._waiting[kind(job)].append(_Order(job.id, planned=True))

    def _after_run(self, job: Job, order: _Order, status: str) -> None:
        """Was nach Plan lief und scheiterte, bekommt bald weitere Versuche. Ein Sync läuft ohnehin oft."""
        with self._cond, closing(open_db()) as db:
            state = db.plan_state(job.id)
            if state is None or state.schedule != job.schedule:
                return
            now, regular, retries = self.clock(), _next(job, self.clock()), 0
            next_at = regular
            if order.planned and status == "failed" and kind(job) != "sync" and state.retries < RETRIES:
                retries, soon = state.retries + 1, (now + RETRY_AFTER).isoformat(timespec="seconds")
                next_at = min(regular, soon) if regular else soon
            db.put_plan_state(job.id, PlanState(job.schedule, next_at, retries))

    # --- Ausführen

    def _work(self, mode: str) -> None:
        while True:
            with self._cond:
                order = self._take(mode)
                while order is None:
                    if self._stopping.is_set():
                        return
                    self._cond.wait()
                    order = self._take(mode)
                self._active[mode] = order
            try:
                self._execute(order)
            except Exception as exc:
                log.exception("Unerwarteter Fehler im Job %s", order.job)
                self._errors[order.job] = f"Unerwarteter Fehler: {exc}"
            finally:
                with self._cond:
                    self._active[mode] = None

    def _take(self, mode: str) -> _Order | None:
        orders, now = self._waiting[mode], self.clock()
        for i, order in enumerate(orders):
            if self._stopping.is_set():
                return None
            if order.not_before is None or order.not_before <= now:
                return orders.pop(i)
        return None

    def _execute(self, order: _Order) -> None:
        try:
            cfg = load_config()
            job = cfg.job(order.job)
        except KeyError:
            return  # inzwischen gelöscht

        def progress(p: Progress) -> None:
            order.progress = p
            if order.cancel.is_set() and (p.done < p.total or not p.total):
                raise Cancelled

        def started(run_id: int) -> None:
            self._checks.pop(job.id, None)
            self._errors.pop(job.id, None)

        with closing(open_db()) as db, client_for(job, order.cancel) as client:
            try:
                result = execute_job(cfg, job, db, client, dry_run=order.check,
                                     approved=order.approved, on_start=started, on_progress=progress)
            except Cancelled:
                return
            except AlreadyRunning:
                if not order.cancel.is_set():
                    with self._cond:
                        again = replace(order, not_before=self.clock() + LOCKED_WAIT, progress=None)
                        self._waiting[kind(job)].insert(0, again)
                return
        if order.check and result.status == "stopped":
            return  # selbst angehalten, dazu gibt es nichts zu melden
        if order.check:
            self._checks[job.id] = {"at": self.clock().isoformat(timespec="seconds"), "status": result.status,
                                    "message": result.message, "planned": result.planned[:SHOWN],
                                    "total": len(result.planned)}
        elif order.resume and result.status == "stopped":
            self._resume_later(job.id)
        else:
            self._after_run(job, order, result.status)

    def _order(self, job_id: str) -> _Order | None:
        orders = [o for o in self._active.values() if o] + [o for queue in self._waiting.values() for o in queue]
        return next((o for o in orders if o.job == job_id), None)

    def uses(self, cloud: str) -> bool:
        """Läuft gerade ein Job mit diesem Anbieter?"""
        with self._cond:
            running = {order.job for order in self._active.values() if order}
        return bool(running) and any(job.id in running and job.cloud == cloud for job in load_config().jobs)

    def _enqueue(self, order: _Order) -> None:
        job = load_config().job(order.job)
        if job.cloud == "disk" and not _present(job, self._disks.look()):
            raise Busy(f"Die Platte „{job.disk_name}“ ist nicht angeschlossen.")
        with self._cond:
            if self._order(job.id):
                raise Busy(f"„{job.name}“ läuft oder wartet schon.")
            self._waiting[kind(job)].append(order)
            self._cond.notify_all()

    # --- Bedienen

    def run_job(self, job_id: str, *, approved_run: int | None = None) -> None:
        self._enqueue(_Order(job_id, approved=self._approval(job_id, approved_run) if approved_run else None))

    def _approval(self, job_id: str, run_id: int) -> set[tuple[str, str]]:
        with closing(open_db()) as db:
            last = _last_finished(db, job_id)
        shown = deletions(last)
        if not last or last.id != run_id or not shown:
            raise ValueError("Diese Liste ist nicht mehr aktuell. Bitte prüfe sie noch einmal.")
        return {(action, path) for action, path in shown}

    def check_job(self, job_id: str) -> None:
        self._enqueue(_Order(job_id, check=True))

    def cancel(self, job_id: str) -> None:
        with self._cond:
            for orders in self._waiting.values():
                orders[:] = [o for o in orders if o.job != job_id]
            order = self._order(job_id)
            if order:
                order.cancel.set()

    def add_job(self, job: Job) -> Job:
        return self._save(replace(job, id=config.new_id()), new=True)

    def update_job(self, job: Job) -> Job:
        return self._save(job, new=False)

    def _save(self, job: Job, new: bool) -> Job:
        _check_folder(job)
        with self._cond:
            cfg = load_config()
            if not new and kind(cfg.job(job.id)) != kind(job):
                raise ValueError("Die Art eines Jobs lässt sich nicht ändern. Leg dafür einen neuen an.")
            if not new and cfg.job(job.id).cloud != job.cloud:
                raise ValueError("Die Cloud eines Jobs lässt sich nicht ändern. Leg dafür einen neuen an.")
            if not new and isinstance(job, Source) and cfg.job(job.id).disk != job.disk:
                raise ValueError("Die Platte eines Jobs lässt sich nicht ändern. Leg dafür einen neuen an.")
            old = None if new else cfg.job(job.id)
            jobs = cfg.of_kind(kind(job))
            if new:
                jobs.append(job)
            else:
                jobs[[j.id for j in jobs].index(job.id)] = job
            if isinstance(old, Source):
                config.validate(cfg)
                self._change_folders(cfg, old, job)
            config.save(cfg)
        self.tick()
        return job

    def arrange(self, wanted: list[tuple[str, str | None]], old: Source | None) -> list[Folder]:
        """Gibt den NAS-Ordnern eines Backups ihren Platz im Ziel. wanted: Pfad und bisheriger Name, None = neu."""
        if not old:
            return arrange(wanted, [], [], set())
        with closing(open_db()) as db:
            taken = {rp.split("/")[0] for rp in db.entries(index_key(load_config(), old))}
            for folder in old.folders:
                if not folder.name:
                    taken |= entries(folder.path)
            return arrange(wanted, old.folders, db.left_folders(old.id), taken)

    def _change_folders(self, cfg: Config, old: Source, job: Source) -> None:
        before, now = {f.name: f for f in old.folders}, {f.name: f for f in job.folders}
        if before.keys() == now.keys():
            return
        if self._order(job.id):
            raise Busy(f"„{old.name}“ läuft oder wartet gerade. Ändere die Ordner, wenn er fertig ist.")
        with closing(open_db()) as db:
            key = index_key(cfg, old)
            for name in before.keys() - now.keys():
                db.leave_folder(job.id, key, before[name], [rp for rp in db.entries(key) if old.folder_of(rp) == before[name]])
            for name in now.keys() - before.keys():
                db.take_folder(job.id, name)

    def delete_job(self, job_id: str) -> None:
        with self._cond:
            cfg = load_config()
            job = cfg.job(job_id)
            if any(o and o.job == job_id for o in self._active.values()):
                raise Busy(f"„{job.name}“ läuft gerade. Halte den Job erst an.")
            self.cancel(job_id)
            cfg.of_kind(kind(job)).remove(job)
            config.save(cfg)
            with closing(open_db()) as db:
                db.drop_job(job_id)

    def sort_jobs(self, ids: list[str]) -> None:
        """Merkt sich die Reihenfolge. Sie gilt für die Anzeige und für Jobs, die zur gleichen Zeit fällig sind."""
        with self._cond:
            cfg = load_config()
            cfg.order = list(dict.fromkeys(ids))
            config.save(cfg)

    def update_settings(self, cloud: str, roots: Roots) -> None:
        with self._cond:
            cfg = load_config()
            if cloud == "filen":
                cfg.filen = roots
            else:
                cfg.remote_root, cfg.archive_root, cfg.deleted_root = roots.backups, roots.archive, roots.deleted
            config.save(cfg)

    # --- Anzeigen

    def status(self) -> dict:
        try:
            cfg = load_config()
        except ValueError as exc:
            return {"config_error": str(exc), "jobs": [], "disks": {"mapped": False, "found": []}}
        seen = self._look(cfg.jobs)
        shown = {"mapped": disks.mapped(), "found": [{"id": d.id, "name": d.name, "free": d.free, "total": d.total} for d in seen]}
        with self._cond, closing(open_db()) as db:
            return {"config_error": None, "jobs": [self._job_status(db, job, _present(job, seen)) for job in cfg.jobs], "disks": shown}

    def _job_status(self, db: Database, job: Job, present: bool) -> dict:
        order, last, plan = self._order(job.id), _last_finished(db, job.id), db.plan_state(job.id)
        state = "idle"
        if order in self._active.values() and order:
            state = "stopping" if order.cancel.is_set() else "checking" if order.check else "running"
        elif order:
            state = "queued"
        problem = self._errors.get(job.id)
        if not problem and last and last.status in ("failed", "ok_with_errors"):
            problem = last.message
        return asdict(job) | {
            "kind": kind(job), "schedule_text": schedule.describe(schedule.parse(job.schedule)), "state": state,
            "progress": asdict(order.progress) if order and order.progress else None,
            "last_run": run_summary(last) if last else None,
            "next_at": plan.next_at if plan and not job.paused else None,
            "check": self._checks.get(job.id), "problem": problem,
            "blocked_run": last.id if last and deletions(last) else None,
            "days": _days(db, job.id, self.clock()), "present": present,
            "waiting": not present and not job.paused and bool(plan and plan.next_at)
            and datetime.fromisoformat(plan.next_at) <= self.clock(),
        }


def run_summary(run: RunRow) -> dict:
    data = asdict(run)
    del data["log_path"], data["details"]
    return data | {"conflicts": _details(run).get("conflicts", 0), "deletions": len(deletions(run))}


def _details(run: RunRow | None) -> dict:
    return json.loads(run.details) if run and run.details else {}


def deletions(run: RunRow | None) -> list[list[str]]:
    return _details(run).get("deletions", [])


def _day_state(run: RunRow) -> str:
    if run.status == "failed" and not deletions(run):
        return "failed"
    return "ok" if run.status == "ok" and not _details(run).get("conflicts") else "warn"


def _days(db: Database, job_id: str, now: datetime) -> list[dict]:
    """Die letzten Tage, heute zuletzt. Ein Tag gilt wie sein letzter Lauf; lief davor etwas schief, bleibt ein Hinweis."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    first = today - timedelta(days=DAYS - 1)
    days = {(first + timedelta(days=n)).date().isoformat(): {"state": "none", "runs": 0, "files": 0} for n in range(DAYS)}
    for run in db.runs_since(job_id, first):
        day = days.get(datetime.fromisoformat(run.started_at).astimezone().date().isoformat())
        if day is None:
            continue
        state = _day_state(run)
        day["state"] = "warn" if state == "ok" and day["state"] in ("warn", "failed") else state
        day["runs"] += 1
        day["files"] += run.new_count + run.changed_count + run.deleted_count
    return [{"day": name} | day for name, day in days.items()]


def _last_finished(db: Database, job_id: str) -> RunRow | None:
    return next((r for r in db.runs(job=job_id, limit=2) if r.status != "running"), None)


def _present(job: Job, seen: list[Disk]) -> bool:
    return job.cloud != "disk" or any(disk.id == job.disk for disk in seen)


def _next(job: Job, now: datetime) -> str | None:
    moment = schedule.next_after(schedule.parse(job.schedule), now)
    return moment.isoformat(timespec="seconds") if moment else None


def load_config() -> Config:
    try:
        cfg = config.load()
        config.validate(cfg)
    except (ValueError, TypeError, AttributeError, OSError) as exc:
        raise ValueError(f"Konfiguration ungültig ({config.config_path()}): {exc}") from exc
    return cfg


def _check_folder(job: Job) -> None:
    root = os.environ.get("BACKUP_HUB_NAS_ROOT", "").rstrip("/")
    if root and not all(os.path.normpath(path).startswith(root + "/") for path in nas_folders(job)):
        raise ValueError(f"Der NAS-Ordner muss unter {root} liegen.")
