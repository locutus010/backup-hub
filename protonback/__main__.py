from __future__ import annotations

import argparse
import subprocess
import sys

from protonback import config, scheduler
from protonback.db import AlreadyRunning, Database
from protonback.proton import ProtonClient
from protonback.runner import execute_run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="protonback", description="NAS-Backup nach Proton Drive")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Backup jetzt ausführen")
    sub.add_parser("timer", help="Zeitplan aus der Konfiguration als systemd-Timer einrichten")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    try:
        cfg = config.load()
        config.validate(cfg)
    except (ValueError, TypeError) as exc:
        return _fail(f"Konfiguration ungültig ({config.config_path()}): {exc}")
    if not cfg.sources:
        return _fail(f"Keine Quellen konfiguriert: {config.config_path()}")
    return timer_command(cfg) if args.command == "timer" else run_command(cfg)


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def timer_command(cfg: config.Config) -> int:
    try:
        scheduler.install(cfg.schedule)
    except ValueError as exc:
        return _fail(str(exc))
    except (OSError, subprocess.CalledProcessError) as exc:
        return _fail(f"Timer konnte nicht eingerichtet werden: {getattr(exc, 'stderr', None) or exc}")
    print(f"Timer aktiv, nächster Lauf: {scheduler.next_run()}")
    return 0


def run_command(cfg: config.Config) -> int:
    db = Database(config.state_dir() / "index.sqlite")
    try:
        result = execute_run(cfg, db, ProtonClient(), console=True)
    except AlreadyRunning as exc:
        return _fail(str(exc))
    if result.status == "ok":
        return 0
    notify(f"Backup: {result.status} — {result.message}")
    return 1


def notify(body: str) -> None:
    try:
        subprocess.run(["notify-send", "--app-name=protonback", "protonback", body], check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
