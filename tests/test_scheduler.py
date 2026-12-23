import subprocess

import pytest

from protonback import scheduler


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake_run(args, **kwargs):
        seen.append(args)
        return subprocess.CompletedProcess(args, 1 if "quatsch" in args else 0, "", "")

    monkeypatch.setattr(scheduler.subprocess, "run", fake_run)
    return seen


def test_write_units(monkeypatch):
    monkeypatch.setattr(scheduler.shutil, "which", lambda _: "/opt/mit leer/protonback")
    service, timer = scheduler.write_units("*-*-* 03:00:00")
    assert 'ExecStart="/opt/mit leer/protonback" backup' in service.read_text()
    assert "Restart=on-failure" in service.read_text()
    assert "OnCalendar=*-*-* 03:00:00" in timer.read_text()
    assert "Persistent=true" in timer.read_text()


def test_exec_start_falls_back_to_module(monkeypatch):
    monkeypatch.setattr(scheduler.shutil, "which", lambda _: None)
    assert scheduler.exec_start().endswith('" -m protonback backup')


def test_install_restarts_timer_so_new_schedule_applies(calls):
    scheduler.install("*-*-* 04:00:00")
    assert calls[1:] == [["systemctl", "--user", "daemon-reload"],
                         ["systemctl", "--user", "enable", "protonback.timer"],
                         ["systemctl", "--user", "restart", "protonback.timer"]]


def test_install_rejects_invalid_schedule_before_writing(calls):
    with pytest.raises(ValueError, match="Ungültiger Zeitplan"):
        scheduler.install("quatsch")
    assert not scheduler.systemd_dir().exists()
