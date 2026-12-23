from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE = """[Unit]
Description=protonback Backup-Lauf
StartLimitIntervalSec=2h
StartLimitBurst=4

[Service]
Type=oneshot
ExecStart={exec_start}
Restart=on-failure
RestartSec=10min
"""

TIMER = """[Unit]
Description=protonback Zeitplan

[Timer]
OnCalendar={schedule}
Persistent=true

[Install]
WantedBy=timers.target
"""


def systemd_dir() -> Path:
    default = Path.home() / ".config" / "systemd" / "user"
    return Path(os.environ.get("PROTONBACK_SYSTEMD_DIR", str(default)))


def exec_start() -> str:
    binary = shutil.which("protonback")
    return f'"{binary}" backup' if binary else f'"{sys.executable}" -m protonback backup'


def write_units(schedule: str) -> tuple[Path, Path]:
    d = systemd_dir()
    d.mkdir(parents=True, exist_ok=True)
    service, timer = d / "protonback.service", d / "protonback.timer"
    service.write_text(SERVICE.format(exec_start=exec_start()))
    timer.write_text(TIMER.format(schedule=schedule))
    return service, timer


def install(schedule: str) -> None:
    check = subprocess.run(["systemd-analyze", "calendar", schedule], capture_output=True, text=True)
    if check.returncode != 0:
        raise ValueError(f"Ungültiger Zeitplan: {schedule}")
    write_units(schedule)
    for args in (["daemon-reload"], ["enable", "protonback.timer"], ["restart", "protonback.timer"]):
        subprocess.run(["systemctl", "--user", *args], check=True, capture_output=True, text=True)


def next_run() -> str | None:
    proc = subprocess.run(["systemctl", "--user", "show", "protonback.timer",
                           "-p", "NextElapseUSecRealtime", "--value"], capture_output=True, text=True)
    return proc.stdout.strip() or None
