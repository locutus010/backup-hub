from __future__ import annotations

import argparse
import getpass
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Sequence

from backup_hub import config
from backup_hub.db import AlreadyRunning, Database
from backup_hub.providers import client_for
from backup_hub.runner import execute_job
from backup_hub.login import FilenLogin, all_logins
from backup_hub.service import Service
from backup_hub.web.auth import Auth
from backup_hub.web.server import create_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup-hub", description="NAS-Backup und Sync mit Proton Drive oder Filen")
    sub = parser.add_subparsers(dest="command")
    backup = sub.add_parser("backup", aliases=["run"], help="Backup mit Versionen und Archiv (Standard)")
    sync = sub.add_parser("sync", help="Ordner in beide Richtungen abgleichen, auch Löschungen")
    photos = sub.add_parser("photos", help="Fotos aus Proton Drive aufs NAS laden, nie zurück")
    for command in (backup, sync, photos):
        command.add_argument("--job", metavar="NAME", help="nur diesen Job")
        command.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts ändern")
    sync.add_argument("--force", action="store_true", help="auch ungewöhnlich viele Löschungen ausführen")
    web = sub.add_parser("web", help="Weboberfläche und Zeitpläne starten")
    web.add_argument("--host", default="127.0.0.1", help="0.0.0.0 = im ganzen Netz erreichbar")
    web.add_argument("--port", type=int, default=8765)
    sub.add_parser("password", help="Passwort der Weboberfläche festlegen oder ändern")
    login = sub.add_parser("login", help="Bei einer Cloud anmelden, sonst geht das in der Weboberfläche")
    login.add_argument("cloud", choices=["filen"])
    args = parser.parse_args((sys.argv[1:] if argv is None else argv) or ["backup"])
    if args.command == "web":
        return serve(args.host, args.port)
    if args.command == "password":
        return set_password()
    if args.command == "login":
        return login_filen()
    try:
        cfg = config.load()
        config.validate(cfg)
    except (ValueError, TypeError) as exc:
        return _fail(f"Konfiguration ungültig ({config.config_path()}): {exc}")
    if args.command == "sync":
        return run_jobs(cfg.sync, "Keine Sync-Ordner", cfg, args.job, args.dry_run, args.force)
    if args.command == "photos":
        return run_jobs(cfg.photos, "Keine Foto-Jobs", cfg, args.job, args.dry_run)
    return run_jobs(cfg.sources, "Keine Quellen für das Backup", cfg, args.job, args.dry_run)


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def serve(host: str, port: int) -> int:
    root = os.environ.get("BACKUP_HUB_NAS_ROOT")
    if not root or not os.path.isdir(root):
        return _fail("BACKUP_HUB_NAS_ROOT muss den Ordner nennen, unter dem die NAS-Freigaben liegen.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("backup_hub")
    folder = config.config_dir()
    try:
        for needed in (str(folder), os.environ.get("HOME"), os.environ.get("TMPDIR")):
            if needed:  # HOME und TMPDIR liegen im Container ebenfalls unter /config
                os.makedirs(needed, exist_ok=True)
        writable = os.access(folder, os.W_OK)
    except OSError:
        writable = False
    if not writable:
        return _fail(f"{folder} ist nicht beschreibbar. Gib den Ordner auf dem NAS an den Benutzer des "
                     f"Containers: chown -R {os.getuid()}:{os.getgid()} ORDNER")
    try:
        folder.chmod(0o700)  # hier liegt im Container auch die Anmeldung bei der Cloud
    except OSError as exc:
        log.warning("Rechte von %s nicht einschränkbar: %s", folder, exc)
    auth, service, logins = Auth(folder / "auth.json"), Service(), all_logins()
    try:
        server = create_server(host, port, service, auth, logins)
    except OSError as exc:
        return _fail(f"Port {port} ist nicht verfügbar: {exc}")
    # shutdown() wartet auf serve_forever und darf deshalb nicht im selben Thread laufen.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    service.start()
    log.info("Weboberfläche bereit: http://%s:%d", host, port)
    if not auth.ready:
        log.info("Einmalcode für die erste Anmeldung: %s", auth.setup_code())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    log.info("Beende, laufende Jobs werden angehalten …")
    for login in logins.values():
        login.cancel()
    server.server_close()
    service.stop()
    return 0


def login_filen() -> int:
    login, done = FilenLogin(), threading.Event()
    login.on_connected = done.set
    login.start(input("E-Mail bei Filen: ").strip(), getpass.getpass("Passwort: "),
                getpass.getpass("2FA-Code (leer, wenn du keinen hast): ").strip())
    try:
        while login.state()["state"] == "waiting":
            done.wait(0.1)
    except KeyboardInterrupt:
        login.cancel()
        return 1
    if login.state()["state"] != "connected":
        return _fail(login.state()["message"])
    print("Filen ist verbunden.")
    return 0


def set_password() -> int:
    password = getpass.getpass("Neues Passwort: ")
    if getpass.getpass("Noch einmal: ") != password:
        return _fail("Die Passwörter stimmen nicht überein.")
    try:
        Auth(config.config_dir() / "auth.json").change(password)
    except ValueError as exc:
        return _fail(str(exc))
    print("Passwort geändert. Alle Browser müssen sich neu anmelden.")
    return 0


def run_jobs(jobs: Sequence[config.Job], nothing: str, cfg: config.Config, name: str | None, dry_run: bool,
             force: bool = False) -> int:
    if not jobs:
        return _fail(f"{nothing} konfiguriert: {config.config_path()}")
    chosen = [job for job in jobs if name in (None, job.name)]
    if not chosen:
        return _fail(f"Diesen Job gibt es nicht: {name}")
    db = Database(config.state_dir() / "index.sqlite")
    ok = True
    for job in chosen:
        previous = db.runs(job=job.id, limit=1)
        try:
            with client_for(job) as client:
                result = execute_job(cfg, job, db, client, console=True, dry_run=dry_run, force=force)
        except AlreadyRunning as exc:
            return _fail(str(exc))
        ok = ok and result.status == "ok"
        # Der Sync läuft oft: denselben Fehler nicht bei jedem Lauf erneut melden.
        repeated = config.kind(job) == "sync" and previous and previous[0].message == result.message
        if not dry_run and ((result.status != "ok" and not repeated) or getattr(result, "conflicts", 0)):
            notify(f"{job.name}: {result.message}")
    return 0 if ok else 1


def notify(body: str) -> None:
    try:
        subprocess.run(["notify-send", "--app-name=Backup Hub", "Backup Hub", body], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
