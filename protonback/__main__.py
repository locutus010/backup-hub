from __future__ import annotations

import argparse
import subprocess
import sys

from protonback import config, scheduler
from protonback.db import AlreadyRunning, Database
from protonback.proton import ProtonClient
from protonback.runner import execute_run, execute_sync


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="protonback", description="NAS-Backup und Sync mit Proton Drive")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("backup", aliases=["run"], help="Backup mit Versionen und Archiv (Standard)")
    sync = sub.add_parser("sync", help="Ordner in beide Richtungen abgleichen, auch Löschungen")
    sync.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts ändern")
    sync.add_argument("--force", action="store_true", help="auch ungewöhnlich viele Löschungen ausführen")
    sub.add_parser("timer", help="Zeitpläne aus der Konfiguration als systemd-Timer einrichten")
    args = parser.parse_args(argv)
    try:
        cfg = config.load()
        config.validate(cfg)
    except (ValueError, TypeError) as exc:
        return _fail(f"Konfiguration ungültig ({config.config_path()}): {exc}")
    if args.command == "timer":
        return timer_command(cfg)
    if args.command == "sync":
        return sync_command(cfg, args.dry_run, args.force)
    return backup_command(cfg)


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def timer_command(cfg: config.Config) -> int:
    if not cfg.sources and not cfg.sync:
        return _fail(f"Nichts konfiguriert: {config.config_path()}")
    try:
        for unit, wanted, schedule, command, retry in (
                ("protonback", cfg.sources, cfg.schedule, "backup", True),
                ("protonback-sync", cfg.sync, cfg.sync_schedule, "sync", False)):
            if wanted:
                scheduler.install(unit, schedule, command, retry)
                print(f"Timer für {command} aktiv, nächster Lauf: {scheduler.next_run(unit)}")
            else:
                scheduler.remove(unit)
    except ValueError as exc:
        return _fail(str(exc))
    except (OSError, subprocess.CalledProcessError) as exc:
        return _fail(f"Timer konnte nicht eingerichtet werden: {getattr(exc, 'stderr', None) or exc}")
    return 0


def backup_command(cfg: config.Config) -> int:
    if not cfg.sources:
        return _fail(f"Keine Quellen für das Backup konfiguriert: {config.config_path()}")
    db = Database(config.state_dir() / "index.sqlite")
    try:
        result = execute_run(cfg, db, ProtonClient(), console=True)
    except AlreadyRunning as exc:
        return _fail(str(exc))
    if result.status == "ok":
        return 0
    notify(f"Backup: {result.status} — {result.message}")
    return 1


def sync_command(cfg: config.Config, dry_run: bool, force: bool) -> int:
    if not cfg.sync:
        return _fail(f"Keine Sync-Ordner konfiguriert: {config.config_path()}")
    db = Database(config.state_dir() / "index.sqlite")
    previous = db.last_runs(1, mode="sync")
    try:
        result = execute_sync(cfg, db, ProtonClient(), console=True, dry_run=dry_run, force=force)
    except AlreadyRunning as exc:
        return _fail(str(exc))
    # Der Sync läuft oft: denselben Fehler nicht bei jedem Lauf erneut melden.
    news = result.status != "ok" and not (previous and previous[0].message == result.message)
    if not dry_run and (news or result.conflicts):
        notify(f"Sync: {result.status} — {result.message}")
    return 0 if result.status == "ok" else 1


def notify(body: str) -> None:
    try:
        subprocess.run(["notify-send", "--app-name=protonback", "protonback", body], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
