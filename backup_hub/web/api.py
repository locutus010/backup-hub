"""Die JSON-Schnittstelle: Adressen und was sie tun. HTTP selbst steckt in server.py."""
from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from backup_hub import browse, clis, config, disks
from backup_hub.cloud import CLOUDS, ONLINE, AuthError, CliMissing, Cloud, CloudError, NotFoundError, TargetMissing, TargetProblem
from backup_hub.config import Job, PhotoJob, Roots, Source, SyncPair, nas_folders
from backup_hub.diff import WORK_DIR
from backup_hub.login import Connection, FilenLogin, ProtonLogin
from backup_hub.photos import READ_ONLY
from backup_hub.providers import client_for, open_client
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
    installers: dict[str, clis.Installer]
    offers: dict[str, clis.Release] = field(default_factory=dict)  # zuletzt gezeigte neueste Version je Cloud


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
    path: str  # <id> = Job, <n> = Zahl, <cloud> = proton oder filen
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
    return r.app.service.status() | {"clouds": {
        cloud: {"label": CLOUDS[cloud].label, "cli": clis.state(cloud)["source"] != "none"} | connection.state()
        for cloud, connection in r.app.connections.items()}}


def _job(r: Request, old: Job | None = None) -> Job:
    kind, name = r.text("kind"), r.text("name").strip()
    rows = _folder_rows(r, old) if kind == "backup" else [(r.text("local_path"), None)]
    local = rows[0][0]
    values = {"name": name, "local_path": local, "schedule": r.text("schedule"), "paused": r._typed("paused", bool)}
    if not name:
        raise ApiError(400, "Der Job braucht einen Namen.")
    values["cloud"] = r.text("cloud") if "cloud" in r.body else old.cloud if old else "proton"
    if values["cloud"] not in CLOUDS:
        raise ApiError(400, "Diese Cloud gibt es nicht.")
    if old:
        values |= {"id": old.id, "require_mount": old.require_mount}
    if kind != "photos":
        values["remote_path"] = r.text("remote_path").strip()
    if kind == "backup":
        if values["cloud"] == "disk":
            values |= _disk(r, old)
        first, *more = r.app.service.arrange(rows, old if isinstance(old, Source) else None)
        values |= {"local_path": first.path, "folder": first.name, "more": more}
        job: Job = Source(**values, keep_days=r._typed("keep_days", int))
    elif kind == "sync":
        if "trash_days" in r.body:
            values["trash_days"] = r._typed("trash_days", int)
        elif isinstance(old, SyncPair):
            values["trash_days"] = old.trash_days
        job = SyncPair(**values)
    elif kind == "photos":
        job = PhotoJob(**values)
    else:
        raise ApiError(400, "Unbekannte Art von Job.")
    for path in set(nas_folders(job)) - set(nas_folders(old) if old else []):
        if os.path.isabs(path) and "\0" not in path and _inside_nas(path) and not os.path.isdir(path):
            raise ApiError(400, f"Diesen NAS-Ordner gibt es nicht: {path}")
    if kind == "photos" and os.path.isdir(local) and _inside_nas(local) and not os.access(local, os.W_OK):
        raise ApiError(400, READ_ONLY)
    return job


def _folder_rows(r: Request, old: Job | None) -> list[tuple[str, str | None]]:
    """Die NAS-Ordner eines Backups, je mit ihrem bisherigen Platz im Ziel. Neue Zeilen haben noch keinen."""
    if "folders" not in r.body:  # nur der erste Ordner ist genannt
        rest = [(f.path, f.name) for f in old.more] if isinstance(old, Source) else []
        return [(r.text("local_path"), old.folder if isinstance(old, Source) else None), *rest]
    rows = r._typed("folders", list)
    if not rows or not all(isinstance(row, dict) and row.keys() == {"path", "name"} and isinstance(row["path"], str) and row["path"]
                           and isinstance(row["name"], str | None) for row in rows):
        raise ApiError(400, "Angabe fehlt oder ist ungültig: folders")
    return [(row["path"], row["name"]) for row in rows]


def _disk(r: Request, old: Job | None) -> dict:
    """Die Platte eines Jobs steht seit dem Anlegen fest. Dafür muss sie angeschlossen sein, später nicht mehr."""
    if isinstance(old, Source) and r.body.get("disk") in (None, old.disk):
        return {"disk": old.disk, "disk_name": old.disk_name}
    if not r.body.get("disk"):
        raise ApiError(400, "Bitte wähle eine Platte aus.")
    try:
        disk = disks.locate(r.text("disk"), "")
    except TargetMissing:
        raise ApiError(409, "Diese Platte ist gerade nicht angeschlossen.")
    return {"disk": disk.id, "disk_name": disk.name}


@route("POST", "/api/disks")
def set_up_disk(r: Request):
    disk = disks.set_up(r.text("name"))
    return {"id": disk.id, "name": disk.name}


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


@route("PUT", "/api/order")
def sort_jobs(r: Request):
    ids = r._typed("jobs", list)
    if not all(isinstance(job_id, str) for job_id in ids):
        raise ApiError(400, "Angabe fehlt oder ist ungültig: jobs")
    r.app.service.sort_jobs(ids)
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


@contextmanager
def _client(cloud: str, job: Job | None = None) -> Iterator[Cloud]:
    """Zugang zum Ziel, dessen Fehler den richtigen Anbieter nennen."""
    name = CLOUDS[cloud].short
    try:
        with client_for(job) if job else open_client(cloud) as client:
            yield client
    except TargetProblem as exc:
        raise ApiError(409, str(exc))
    except AuthError:
        raise ApiError(409, f"{name} ist nicht verbunden.")
    except CliMissing as exc:
        raise ApiError(409, str(exc))
    except NotFoundError:
        raise
    except CloudError as exc:
        raise ApiError(502, f"{name} antwortet nicht wie erwartet: {exc}")


def _files(r: Request, action: Callable, *args):
    cfg = load_config()
    job = cfg.job(r.params["id"])
    if isinstance(job, PhotoJob):
        raise ApiError(400, "Die Fotos liegen als normale Dateien auf dem NAS, alte Versionen gibt es davon nicht.")
    with closing(open_db()) as db, _client(job.cloud, job) as client:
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
    path = _files(r, browse.restore, r.text("path"), version)
    return {"path": path, "place": str(load_config().job(r.params["id"]).on_nas(path))}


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
def browse_nas(r: Request):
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
    cloud = r.query.get("cloud")
    if cloud not in ONLINE:
        raise ApiError(400, "Diese Cloud gibt es nicht.")
    top = CLOUDS[cloud].root or "/"
    path, below = r.query.get("path") or top, top.rstrip("/") + "/"
    if path != top and (not path.startswith(below) or {"", ".", ".."} & set(path[len(below):].split("/"))):
        raise ApiError(400, f"Dieser Ordner liegt nicht unter {top}.")
    with _client(cloud) as client:
        names = sorted((n.name for n in client.nodes(path) if n.kind == "folder" and n.name and "/" not in n.name),
                       key=str.casefold)
    return {"path": path, "parent": None if path == top else path.rsplit("/", 1)[0] or "/",
            "folders": [{"name": n, "path": f"{path.rstrip('/')}/{n}"} for n in names]}


# --- Einstellungen und Clouds

@route("GET", "/api/settings")
def settings(r: Request):
    return {"nas_root": os.environ["BACKUP_HUB_NAS_ROOT"]}


@route("GET", "/api/clouds")
def clouds(r: Request):
    cfg = load_config()
    return {cloud: {"label": info.label, "root": info.root or "/", "photos": info.photos, "cli": clis.state(cloud),
                    "install": r.app.installers[cloud].state(), "connection": r.app.connections[cloud].state(),
                    "login": r.app.logins[cloud].state(), "remote_root": cfg.roots(cloud).backups,
                    "archive_root": cfg.roots(cloud).archive, "deleted_root": cfg.roots(cloud).deleted}
            for cloud, info in ONLINE.items()}


@route("PUT", "/api/clouds/<cloud>/settings")
def change_settings(r: Request):
    r.app.service.update_settings(r.params["cloud"], Roots(*(r.text(name).rstrip("/") for name in
                                                              ("remote_root", "archive_root", "deleted_root"))))
    return {}


def _idle_cloud(r: Request) -> str:
    cloud = r.params["cloud"]
    if r.app.service.uses(cloud):
        raise ApiError(409, f"Gerade läuft ein Job mit {CLOUDS[cloud].short}. Warte, bis er fertig ist.")
    return cloud


@route("POST", "/api/clouds/<cloud>/cli")
def load_cli(r: Request):
    cloud, wanted = _idle_cloud(r), r.text("version")
    if wanted == "tested":
        release = clis.tested(cloud)
    elif wanted == "latest":
        # Geladen wird genau das, was der Nutzer gesehen und bestätigt hat.
        release = r.app.offers.get(cloud)
        if not release or release.version != r.text("number"):
            raise ApiError(409, "Diese Angabe ist nicht mehr aktuell. Suche noch einmal nach der neuesten Version.")
    else:
        raise ApiError(400, "Unbekannte Version.")
    if not r.app.installers[cloud].start(release):
        raise ApiError(409, f"Die {clis.name(cloud)} wird gerade schon geladen.")
    return {}


@route("POST", "/api/clouds/<cloud>/cli/latest")
def latest_cli(r: Request):
    cloud = r.params["cloud"]
    release = r.app.offers[cloud] = clis.latest(cloud)
    return {"version": release.version, "tested": release.version == clis.state(cloud)["tested"]}


@route("POST", "/api/clouds/<cloud>/cli/rollback")
def previous_cli(r: Request):
    cloud = _idle_cloud(r)
    try:
        clis.rollback(cloud)
    except CloudError as exc:
        raise ApiError(409, str(exc))
    r.app.connections[cloud].restart()
    return {}


def _secret(r: Request, name: str) -> str:
    value = r.text(name)
    if not value or len(value) > 1000 or any(ord(c) < 32 for c in value):
        raise ApiError(400, "Bitte gib E-Mail und Passwort an.")
    return value


@route("POST", "/api/clouds/<cloud>/login")
def cloud_login(r: Request):
    login = r.app.logins[r.params["cloud"]]
    if isinstance(login, ProtonLogin):
        login.start()
    else:
        email, password = _secret(r, "email").strip(), _secret(r, "password")
        login.start(email, password, _secret(r, "code").strip() if r.body.get("code") else "")
    return {}


@route("POST", "/api/clouds/<cloud>/cancel")
def cancel_login(r: Request):
    r.app.logins[r.params["cloud"]].cancel()
    return {}


@route("POST", "/api/clouds/<cloud>/logout")
def cloud_logout(r: Request):
    cloud = _idle_cloud(r)
    try:
        r.app.logins[cloud].sign_out()
    except CloudError as exc:
        raise ApiError(502, str(exc))
    finally:
        r.app.connections[cloud].restart()
    return {}
