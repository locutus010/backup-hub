from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE = """[Unit]
Description=protonback {command}
{limit}
[Service]
Type=oneshot
ExecStart={exec_start}
{restart}"""

# Nach einem Fehlschlag, etwa ohne Netz kurz nach dem Hochfahren: höchstens vier Starts in zwei Stunden.
LIMIT = "StartLimitIntervalSec=2h\nStartLimitBurst=4\n"
RESTART = "Restart=on-failure\nRestartSec=10min\n"

TIMER = """[Unit]
Description=protonback Zeitplan für {command}

[Timer]
OnCalendar={schedule}
Persistent=true

[Install]
WantedBy=timers.target
"""


def systemd_dir() -> Path:
    default = Path.home() / ".config" / "systemd" / "user"
    return Path(os.environ.get("PROTONBACK_SYSTEMD_DIR", str(default)))


def exec_start(command: str) -> str:
    binary = shutil.which("protonback")
    return f'"{binary}" {command}' if binary else f'"{sys.executable}" -m protonback {command}'


def write_units(unit: str, schedule: str, command: str, retry: bool) -> tuple[Path, Path]:
    d = systemd_dir()
    d.mkdir(parents=True, exist_ok=True)
    service, timer = d / f"{unit}.service", d / f"{unit}.timer"
    service.write_text(SERVICE.format(command=command, exec_start=exec_start(command),
                                      limit=LIMIT if retry else "", restart=RESTART if retry else ""))
    timer.write_text(TIMER.format(command=command, schedule=schedule))
    return service, timer


def _systemctl(*args: str) -> None:
    subprocess.run(["systemctl", "--user", *args], check=True, capture_output=True, text=True)


def install(unit: str, schedule: str, command: str, retry: bool) -> None:
    check = subprocess.run(["systemd-analyze", "calendar", schedule], capture_output=True, text=True)
    if check.returncode != 0:
        raise ValueError(f"Ungültiger Zeitplan: {schedule}")
    write_units(unit, schedule, command, retry)
    _systemctl("daemon-reload")
    _systemctl("enable", f"{unit}.timer")
    _systemctl("restart", f"{unit}.timer")


def remove(unit: str) -> None:
    service, timer = systemd_dir() / f"{unit}.service", systemd_dir() / f"{unit}.timer"
    if not timer.exists():
        return
    _systemctl("disable", "--now", f"{unit}.timer")
    timer.unlink()
    service.unlink(missing_ok=True)
    _systemctl("daemon-reload")


def next_run(unit: str = "protonback") -> str | None:
    proc = subprocess.run(["systemctl", "--user", "show", f"{unit}.timer",
                           "-p", "NextElapseUSecRealtime", "--value"], capture_output=True, text=True)
    return proc.stdout.strip() or None
