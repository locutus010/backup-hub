from __future__ import annotations

import argparse
import getpass
import subprocess
import sys
from collections.abc import Sequence

from protonback import config
from protonback.db import AlreadyRunning, Database
from protonback.proton import ProtonClient
from protonback.runner import execute_job
from protonback.web.auth import Auth


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="protonback", description="NAS-Backup und Sync mit Proton Drive")
    sub = parser.add_subparsers(dest="command")
    backup = sub.add_parser("backup", aliases=["run"], help="Backup mit Versionen und Archiv (Standard)")
    sync = sub.add_parser("sync", help="Ordner in beide Richtungen abgleichen, auch Löschungen")
    for command in (backup, sync):
        command.add_argument("--job", metavar="NAME", help="nur diesen Job")
        command.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts ändern")
    sync.add_argument("--force", action="store_true", help="auch ungewöhnlich viele Löschungen ausführen")
    sub.add_parser("password", help="Passwort der Weboberfläche festlegen oder ändern")
    args = parser.parse_args((sys.argv[1:] if argv is None else argv) or ["backup"])
    if args.command == "password":
        return set_password()
    try:
        cfg = config.load()
        config.validate(cfg)
    except (ValueError, TypeError) as exc:
        return _fail(f"Konfiguration ungültig ({config.config_path()}): {exc}")
    if args.command == "sync":
        return run_jobs(cfg.sync, "Keine Sync-Ordner", cfg, args.job, args.dry_run, args.force)
    return run_jobs(cfg.sources, "Keine Quellen für das Backup", cfg, args.job, args.dry_run)


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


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
            result = execute_job(cfg, job, db, ProtonClient(), console=True, dry_run=dry_run, force=force)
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
        subprocess.run(["notify-send", "--app-name=protonback", "protonback", body], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
