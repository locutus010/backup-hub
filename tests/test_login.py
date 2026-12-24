import logging
import time

import pytest

from backup_hub import login as login_module
from backup_hub.login import Connection, Login


def wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "Zeit abgelaufen"
        time.sleep(0.01)


@pytest.fixture
def login(remote):
    remote.patch(logged_in=False)
    login = Login()
    yield login
    login.cancel()


def started(login):
    login.start()
    wait(lambda: login.state()["url"] or login.state()["state"] == "failed")
    return login.state()


def test_login_shows_link_then_connects(login, remote, caplog):
    caplog.set_level(logging.DEBUG)
    assert login.state() == {"state": "idle", "url": None, "message": ""}
    state = started(login)
    assert state["state"] == "waiting" and state["url"].startswith("https://account.proton.me/")
    remote.patch(approve=True)
    wait(lambda: login.state()["state"] == "connected")
    assert login.state()["url"] is None
    assert "account.proton.me" not in caplog.text


def test_second_start_keeps_first_link(login):
    first = started(login)["url"]
    process = login._process
    login.start()
    assert login.state()["url"] == first and login._process is process


@pytest.mark.parametrize("url", ["https://proton.me.boese.example/x", "http://account.proton.me/x",
                                 "https://boeseproton.me/x"])
def test_foreign_link_is_not_shown(login, remote, url):
    remote.patch(login_url=url)
    state = started(login)
    assert state["state"] == "failed" and state["url"] is None and url not in state["message"]


def test_cancel_and_timeout_end_the_process(login, monkeypatch):
    started(login)
    process = login._process
    login.cancel()
    wait(lambda: process.poll() is not None)
    assert login.state()["state"] == "idle"
    monkeypatch.setattr(login_module, "TIMEOUT", 0.3)
    login.start()
    wait(lambda: login.state()["state"] == "failed")
    assert "abgelaufen" in login.state()["message"] and login._process.poll() is not None


def test_failure_is_explained(login, remote):
    started(login)
    remote.patch(approve=False)
    wait(lambda: login.state()["state"] == "failed")
    assert "Login denied" in login.state()["message"] and "https://" not in login.state()["message"]


def test_missing_program_is_explained(login, monkeypatch):
    monkeypatch.setenv("PROTON_DRIVE_CLI", "/gibt/es/nicht")
    login = Login()
    login.start()
    wait(lambda: login.state()["state"] == "failed")


def test_connection_is_checked_in_background(remote):
    now = [1000.0]
    connection = Connection(clock=lambda: now[0])
    assert connection.state()["connected"] is None
    wait(lambda: connection.state()["connected"] is True)
    remote.patch(logged_in=False)
    assert connection.state()["connected"] is True
    now[0] += 301
    connection.state()
    wait(lambda: connection.state()["connected"] is False)
    remote.patch(logged_in=True)
    connection.refresh()
    wait(lambda: connection.state()["connected"] is True)
