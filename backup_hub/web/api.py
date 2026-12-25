"""Die JSON-Schnittstelle: Adressen und was sie tun. HTTP selbst steckt in server.py."""
from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from backup_hub import browse, config
from backup_hub.config import Job, Source, SyncPair
from backup_hub.diff import WORK_DIR
from backup_hub.login import Connection, FilenLogin, ProtonLogin
from backup_hub.providers import open_client
from backup_hub.service import Service, deletions, load_config, open_db, run_summary
from backup_hub.web.auth import SESSION_SECONDS, Auth

LOG_CHUNK = 256 * 1024
PAGE = 50
TRASH_SHOWN = 2000


class ApiError(Exception):
    def __init__(self, status: int, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status, self.headers = status, headers or {}


@dataclass
class App:
    service: Service
    auth: Auth
    logins: dict[str, ProtonLogin | FilenLogin]
    connections: dict[str, Connection]


@dataclass
class Request:
    app: App
    params: dict[str, str]
    query: dict[str, str]
    body: dict
    token: str
    new_token: str | None = None  # setzt das Cookie; "" löscht es

    def text(self, name: str) -> str:
        return self._typed(name, str)

    def _typed(self, name: str, kind: type):
        value = self.body.get(name)
        if type(value) is not kind:
            raise ApiError(400, f"Angabe fehlt oder ist ungültig: {name}")
        return value


@dataclass
class Download:
    """Antwort als Datei. Ihr Ordner wird nach dem Senden gelöscht."""

    path: Path


@dataclass
class Route:
    method: str
    path: str  # <id> = Job, <n> = Zahl
    run: Callable[[Request], object]
    public: bool = False


ROUTES: list[Route] = []


def route(method: str, path: str, *, public: bool = False):
    def add(fn: Callable[[Request], object]):
        ROUTES.append(Route(method, path, fn, public))
        return fn
    return add


def cookie(token: str) -> str:
    age = SESSION_SECONDS if token else 0
    return f"bh_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}"


# --- Anmeldung

@route("GET", "/health", public=True)
def health(r: Request):
    return {"ok": True}


@route("GET", "/api/state", public=True)
def state(r: Request):
    return {"setup": not r.app.auth.ready, "signed_in": r.app.auth.valid(r.token)}


@route("POST", "/api/setup", public=True)
def setup(r: Request):
    password = r.text("password")
    r.app.auth.set_up(r.text("code"), password)
    r.new_token = r.app.auth.login(password)
    return {}


@route("POST", "/api/login", public=True)
def sign_in(r: Request):
    r.new_token = r.app.auth.login(r.text("password"))
    if not r.new_token:
        raise ApiError(401, "Das Passwort stimmt nicht.")
    return {}


@route("POST", "/api/logout")
def sign_out(r: Request):
    r.app.auth.logout(r.token)
    r.new_token = ""
    return {}


@route("POST", "/api/password")
def change_password(r: Request):
    new = r.text("new")
    if not r.app.auth.login(r.text("old")):
        raise ApiError(400, "Das bisherige Passwort stimmt nicht.")
    r.app.auth.change(new)
    r.new_token = r.app.auth.login(new)
    return {}


# --- Jobs

@route("GET", "/api/status")
def status(r: Request):
    return r.app.service.status() | {"proton": r.app.connections["proton"].state()}


def _job(r: Request, old: Job | None = None) -> Job:
    kind, name, local = r.text("kind"), r.text("name").strip(), r.text("local_path")
    values = {"name": name, "local_path": local, "remote_path": r.text("remote_path").strip(),
              "schedule": r.text("schedule"), "paused": r._typed("paused", bool)}
    if not name:
        raise ApiError(400, "Der Job braucht einen Namen.")
    if old:
        values |= {"id": old.id, "require_mount": old.require_mount}
    if kind == "backup":
        job: Job = Source(**values, keep_days=r._typed("keep_days", int))
    elif kind == "sync":
        job = SyncPair(**values)
    else:
        raise ApiError(400, "Unbekannte Art von Job.")
    if (not old or old.local_path != local) and os.path.isabs(local) and "\0" not in local \
            and _inside_nas(local) and not os.path.isdir(local):
        raise ApiError(400, f"Diesen NAS-Ordner gibt es nicht: {local}")
    return job


def _shown(r: Request, job: Job) -> dict:
    return next(j for j in r.app.service.status()["jobs"] if j["id"] == job.id)


@route("POST", "/api/jobs")
def add_job(r: Request):
    return _shown(r, r.app.service.add_job(_job(r)))


@route("PUT", "/api/jobs/<id>")
def change_job(r: Request):
    return _shown(r, r.app.service.update_job(_job(r, load_config().job(r.params["id"]))))


@route("DELETE", "/api/jobs/<id>")
def delete_job(r: Request):
    r.app.service.delete_job(r.params["id"])
    return {}


@route("POST", "/api/jobs/<id>/run")
def run_job(r: Request):
    approved = r._typed("approved_run", int) if "approved_run" in r.body else None
    r.app.service.run_job(r.params["id"], approved_run=approved)
    return {}


@route("POST", "/api/jobs/<id>/check")
def check_job(r: Request):
    r.app.service.check_job(r.params["id"])
    return {}


@route("POST", "/api/jobs/<id>/cancel")
def cancel_job(r: Request):
    r.app.service.cancel(r.params["id"])
    return {}


# --- Läufe

def _number(text: str | None, name: str) -> int | None:
    if text is None:
        return None
    if not text.isascii() or not text.isdigit() or len(text) > 15:
        raise ApiError(400, f"Ungültige Zahl: {name}")
    return int(text)


@route("GET", "/api/runs")
def runs(r: Request):
    try:
        names, unknown = {job.id: job.name for job in load_config().jobs}, "Gelöschter Job"
    except ValueError:
        names, unknown = {}, "Unbekannter Job"  # der Verlauf bleibt lesbar, auch wenn die Config es nicht ist
    with closing(open_db()) as db:
        found = db.runs(job=r.query.get("job"), before=_number(r.query.get("before"), "before"), limit=PAGE)
    return {"runs": [run_summary(run) | {"job_name": names.get(run.job, unknown)} for run in found]}


def _run(r: Request):
    with closing(open_db()) as db:
        run = db.run(int(r.params["n"]))
    if not run:
        raise ApiError(404, "Diesen Lauf gibt es nicht.")
    return run


@route("GET", "/api/runs/<n>")
def run_details(r: Request):
    run = _run(r)
    return run_summary(run) | {"deletions": deletions(run)}


@route("GET", "/api/runs/<n>/log")
def run_log(r: Request):
    run, offset = _run(r), _number(r.query.get("offset", "0"), "offset")
    try:
        with open(run.log_path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(LOG_CHUNK)
    except OSError:
        data = b""  # Logs werden nach 30 Tagen gelöscht
    if len(data) == LOG_CHUNK and b"\n" in data:
        data = data[:data.rindex(b"\n") + 1]
    return {"text": data.decode("utf-8", "replace"), "next": offset + len(data), "running": run.status == "running"}


# --- Dateien und Versionen

def downloads_folder() -> Path:
    return config.state_dir() / "downloads"


def _files(r: Request, action: Callable, *args):
    cfg = load_config()
    job = cfg.job(r.params["id"])
    with closing(open_db()) as db, open_client(job.cloud) as client:
        return action(cfg, job, db, client, *args)


def _sync_job(r: Request) -> SyncPair:
    job = load_config().job(r.params["id"])
    if not isinstance(job, SyncPair):
        raise ApiError(400, "Einen NAS-Papierkorb gibt es nur beim Sync.")
    return job


@route("GET", "/api/jobs/<id>/files")
def job_files(r: Request):
    path = r.query.get("path", "")
    return {"path": path, "entries": [asdict(e) for e in _files(r, browse.list_folder, path)]}


@route("GET", "/api/jobs/<id>/history")
def file_history(r: Request):
    return {"versions": _files(r, browse.history, r.query.get("path", ""))}


@route("GET", "/api/jobs/<id>/download")
def download(r: Request):
    version = _number(r.query.get("version"), "version")
    downloads_folder().mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=downloads_folder()))
    try:
        return Download(_files(r, browse.fetch, r.query.get("path", ""), version, folder))
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


@route("POST", "/api/jobs/<id>/restore")
def restore(r: Request):
    version = None if r.body.get("version") is None else r._typed("version", int)
    return {"path": _files(r, browse.restore, r.text("path"), version)}


@route("GET", "/api/jobs/<id>/trash")
def trash(r: Request):
    found = browse.nas_trash(_sync_job(r))
    return {"files": found[:TRASH_SHOWN], "total": len(found)}


@route("POST", "/api/jobs/<id>/put-back")
def put_back(r: Request):
    return {"path": browse.put_back(_sync_job(r), r.text("stamp"), r.text("path"))}


# --- Ordnerauswahl

def nas_root() -> str:
    return os.path.realpath(os.environ["BACKUP_HUB_NAS_ROOT"])


def _inside_nas(path: str) -> bool:
    root, real = nas_root(), os.path.realpath(path)
    return real == root or real.startswith(root + "/")


@route("GET", "/api/folders/nas")
def nas_folders(r: Request):
    root = os.path.normpath(os.environ["BACKUP_HUB_NAS_ROOT"])
    path = r.query.get("path") or root
    if "\0" in path or os.path.normpath(path) != path or not (path == root or path.startswith(root + "/")) \
            or not _inside_nas(path):
        raise ApiError(400, "Dieser Ordner liegt nicht im NAS-Bereich.")
    try:
        with os.scandir(path) as entries:
            names = sorted((e.name for e in entries if e.is_dir(follow_symlinks=False) and e.name != WORK_DIR),
                           key=str.casefold)
    except FileNotFoundError:
        raise ApiError(404, "Diesen Ordner gibt es nicht mehr.")
    except OSError as exc:
        raise ApiError(400, f"Ordner nicht lesbar: {exc.strerror}")
    return {"path": path, "parent": None if path == root else str(Path(path).parent),
            "folders": [{"name": n, "path": f"{path}/{n}"} for n in names]}


@route("GET", "/api/folders/cloud")
def cloud_folders(r: Request):
    path = r.query.get("path") or "/my-files"
    parts = path.split("/")
    if parts[:2] != ["", "my-files"] or {"", ".", ".."} & set(parts[1:]):
        raise ApiError(400, "Dieser Ordner liegt nicht unter /my-files.")
    with open_client("proton") as client:
        names = sorted((n.name for n in client.nodes(path) if n.kind == "folder" and n.name and "/" not in n.name),
                       key=str.casefold)
    return {"path": path, "parent": path.rsplit("/", 1)[0] if len(parts) > 2 else None,
            "folders": [{"name": n, "path": f"{path}/{n}"} for n in names]}


# --- Einstellungen und Proton

@route("GET", "/api/settings")
def settings(r: Request):
    cfg = load_config()
    return {"remote_root": cfg.remote_root, "archive_root": cfg.archive_root,
            "nas_root": os.environ["BACKUP_HUB_NAS_ROOT"]}


@route("PUT", "/api/settings")
def change_settings(r: Request):
    r.app.service.update_settings("proton", r.text("remote_root").rstrip("/"), r.text("archive_root").rstrip("/"))
    return settings(r)


@route("GET", "/api/proton")
def proton(r: Request):
    return {"connection": r.app.connections["proton"].state(), "login": r.app.logins["proton"].state()}


@route("POST", "/api/proton/login")
def proton_login(r: Request):
    r.app.logins["proton"].start()
    return {}


@route("POST", "/api/proton/cancel")
def proton_cancel(r: Request):
    r.app.logins["proton"].cancel()
    return {}
