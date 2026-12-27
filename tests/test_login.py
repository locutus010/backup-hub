import base64
import json
import logging
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from backup_hub import login as login_module
from backup_hub.cloud import CloudError
from backup_hub.filen import AUTH_FILE, FilenClient
from backup_hub.login import Connection, FilenLogin, ProtonLogin
from backup_hub.proton import ProtonClient
from tests.conftest import FILEN_ACCOUNT


def wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "Zeit abgelaufen"
        time.sleep(0.01)


@pytest.fixture
def login(remote):
    remote.patch(logged_in=False)
    login = ProtonLogin()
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
    login = ProtonLogin()
    login.start()
    wait(lambda: login.state()["state"] == "failed")


def test_connection_is_checked_in_background(remote):
    now = [1000.0]
    connection = Connection("proton", clock=lambda: now[0])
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


def test_refresh_during_a_check_checks_again(monkeypatch):
    """Sonst bliebe nach der Anmeldung das Ergebnis einer Prüfung stehen, die vorher begann."""
    release, answers = threading.Event(), iter([False, True])

    class Slow:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def check_session(self):
            answer = next(answers)
            release.wait(5)
            return answer

    monkeypatch.setattr(login_module, "open_client", lambda cloud: Slow())
    connection = Connection("filen")
    connection.refresh()
    connection.refresh()
    release.set()
    wait(lambda: connection.state()["connected"] is True)


def test_restart_forgets_the_old_result(remote):
    """Nach dem Verbinden darf die Oberfläche nicht noch „nicht verbunden“ zeigen."""
    remote.patch(logged_in=False)
    connection = Connection("proton")
    wait(lambda: connection.state()["connected"] is False)
    connection.restart()
    assert connection.state() == {"connected": None, "message": ""}
    wait(lambda: connection.state()["connected"] is False)


def test_connection_per_cloud(remote, filen_cloud, monkeypatch):
    proton, filen = Connection("proton"), Connection("filen")
    filen_cloud.patch(expired=True)
    wait(lambda: proton.state()["connected"] is True)
    wait(lambda: filen.state()["connected"] is False)
    assert filen.state()["message"] == "Filen ist nicht verbunden."
    filen_cloud.patch(expired=False, offline=True)
    filen.refresh()
    wait(lambda: filen.state()["connected"] is None)
    assert "Filen nicht erreichbar" in filen.state()["message"]


def test_missing_cli_is_not_connected(monkeypatch, tmp_path):
    for name in ("FILEN_CLI", "PATH"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "filen").mkdir()
    (tmp_path / "filen" / AUTH_FILE).write_text("angemeldet")
    connection = Connection("filen")
    wait(lambda: connection.state()["connected"] is False)
    assert "noch nicht geladen" in connection.state()["message"]


# --- Filen

EMAIL, PASSWORD = FILEN_ACCOUNT["email"], FILEN_ACCOUNT["password"]


@pytest.fixture
def filen_login(filen_cloud, tmp_path):
    (tmp_path / "filen" / AUTH_FILE).unlink()
    login = FilenLogin()
    yield login
    login.cancel()


def finished(login, *args):
    login.start(*args)
    wait(lambda: login.state()["state"] in ("connected", "failed"))
    return login.state()


@pytest.mark.parametrize("code", ["", "123456"])
def test_filen_login_with_and_without_2fa(filen_login, filen_cloud, tmp_path, code):
    filen_cloud.patch(account=FILEN_ACCOUNT | {"code": code})
    called = []
    filen_login.on_connected = lambda: called.append(1)
    assert finished(filen_login, EMAIL, PASSWORD, code) == {"state": "connected", "url": None, "message": ""}
    with FilenClient() as client:
        assert client.check_session() is True
    wait(lambda: called)
    assert [p.name for p in (tmp_path / "filen").iterdir()] == [AUTH_FILE]


def test_filen_login_creates_a_private_folder_and_file(filen_login, tmp_path):
    (tmp_path / "filen").rmdir()
    assert finished(filen_login, EMAIL, PASSWORD)["state"] == "connected"
    folder = tmp_path / "filen"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / AUTH_FILE).stat().st_mode) == 0o600


def test_saved_login_contains_no_password(filen_login, filen_cloud, tmp_path):
    """Die CLI schreibt Passwort und 2FA-Code im Klartext in ihre Datei, braucht sie danach aber nie wieder."""
    filen_cloud.patch(account=FILEN_ACCOUNT | {"code": "123456"})
    assert finished(filen_login, EMAIL, PASSWORD, "123456")["state"] == "connected"
    saved = json.loads(base64.b64decode((tmp_path / "filen" / AUTH_FILE).read_text()))
    assert saved == {"email": EMAIL, "apiKey": "neu", "masterKeys": ["m"], "userId": 1}


def test_unexpected_login_file_is_not_saved(filen_login, tmp_path, monkeypatch):
    odd = tmp_path / "andere-cli"
    odd.write_text(f'#!/bin/sh\necho "{PASSWORD}" > "$FILEN_CLI_DATA_DIR/{AUTH_FILE}"\necho Saved auth config\n')
    odd.chmod(0o755)
    monkeypatch.setenv("FILEN_CLI", str(odd))
    assert "unerwartet" in finished(filen_login, EMAIL, PASSWORD)["message"]
    assert not list((tmp_path / "filen").iterdir())


def test_leftovers_of_a_crash_are_removed(tmp_path, filen_cloud):
    """In einem abgebrochenen Zwischenordner kann noch das Passwort stehen."""
    old, young = tmp_path / "filen/.neu-alt", tmp_path / "filen/.neu-jung"
    for folder in (old, young):
        folder.mkdir()
    os.utime(old, (1, 1))
    FilenLogin()
    assert not old.exists() and young.exists()


def test_filen_login_failure_keeps_old_login(filen_login, tmp_path):
    old = tmp_path / "filen" / AUTH_FILE
    old.write_text("bisherige")
    assert finished(filen_login, EMAIL, "falsch")["state"] == "failed"
    assert old.read_text() == "bisherige" and [p.name for p in old.parent.iterdir()] == [AUTH_FILE]


@pytest.mark.parametrize("password, needs, code, expected", [
    ("falsch", "", "", "E-Mail oder Passwort stimmt nicht."),
    (PASSWORD, "123456", "", "Dein Konto braucht einen 2FA-Code."),
    (PASSWORD, "123456", "654321", "Der 2FA-Code stimmt nicht."),
])
def test_filen_login_messages(filen_login, filen_cloud, password, needs, code, expected):
    filen_cloud.patch(account=FILEN_ACCOUNT | {"code": needs})
    assert finished(filen_login, EMAIL, password, code)["message"] == expected


def test_filen_login_other_failure_shows_no_output(filen_login, filen_cloud):
    filen_cloud.patch(offline=True)
    assert finished(filen_login, EMAIL, PASSWORD)["message"] == "Anmeldung bei Filen gescheitert (Exit-Code 1)."


def test_filen_login_leaks_nothing(filen_login, filen_cloud, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    commands, original = [], login_module.subprocess.Popen

    def popen(command, **kwargs):
        commands.append(command)
        return original(command, **kwargs)

    monkeypatch.setattr(login_module.subprocess, "Popen", popen)
    states = [finished(filen_login, EMAIL, PASSWORD), finished(filen_login, EMAIL, PASSWORD + "x")]
    for secret in (EMAIL, PASSWORD):
        assert secret not in json.dumps(states) + caplog.text + repr(commands) + repr(vars(filen_login))
        assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.name != "filen.json" and secret in p.read_text()]


def test_filen_login_timeout_and_cancel(filen_login, filen_cloud, tmp_path, monkeypatch):
    slow = tmp_path / "langsam"
    slow.write_text("#!/bin/sh\nexec sleep 60\n")
    slow.chmod(0o755)
    monkeypatch.setenv("FILEN_CLI", str(slow))
    filen_login.start(EMAIL, PASSWORD)
    process = filen_login._process
    assert filen_login.state()["state"] == "waiting"
    filen_login.cancel()
    wait(lambda: process.poll() is not None)
    assert filen_login.state()["state"] == "idle"
    monkeypatch.setattr(login_module, "FILEN_TIMEOUT", 0.2)
    assert "abgelaufen" in finished(filen_login, EMAIL, PASSWORD)["message"]
    wait(lambda: not list((tmp_path / "filen").iterdir()))


def test_filen_login_ignores_foreign_credentials(filen_login, monkeypatch):
    """Eine 2FA-Vorgabe aus der Umgebung darf nicht heimlich mitspielen."""
    monkeypatch.setenv("FILEN_2FA_CODE", "aus der Umgebung")
    seen, original = [], login_module.subprocess.Popen
    monkeypatch.setattr(login_module.subprocess, "Popen", lambda c, **k: seen.append(k["env"]) or original(c, **k))
    assert finished(filen_login, EMAIL, PASSWORD)["state"] == "connected"
    assert "FILEN_2FA_CODE" not in seen[0]


def test_filen_login_without_own_folder_points_to_the_terminal(filen_login, monkeypatch):
    monkeypatch.delenv("FILEN_CLI_DATA_DIR")
    assert "Terminal" in finished(filen_login, EMAIL, PASSWORD)["message"]


def test_filen_login_without_cli_is_explained(filen_login, monkeypatch, tmp_path):
    monkeypatch.setenv("FILEN_CLI", str(tmp_path / "fehlt"))
    assert "nicht ausführbar" in finished(filen_login, EMAIL, PASSWORD)["message"]
    assert not list((tmp_path / "filen").iterdir())


# --- Abmelden

@pytest.fixture
def session_files(tmp_path, monkeypatch):
    """So liegt die Anmeldung der Proton-CLI im Container: als Datei, daneben ihr Zwischenspeicher."""
    monkeypatch.setenv("PROTON_DRIVE_CREDENTIALS_STORE", "unsafe_file")
    folder = tmp_path / "proton"
    folder.mkdir()
    for name in ("auth-session.json", "cache-crypto.sqlite", "cache-entities.sqlite", "cache-entities.sqlite-wal", "clientUid.json"):
        (folder / name).write_text("geheim")
    return folder


@pytest.mark.parametrize("fails", [False, True])
def test_proton_sign_out_removes_the_session(remote, session_files, fails):
    """Ohne Netz bricht die CLI beim Abmelden ab und lässt die Anmeldung liegen."""
    remote.patch(logout_fails=fails)
    ProtonLogin().sign_out()
    assert [p.name for p in session_files.iterdir()] == ["clientUid.json"]


def test_proton_sign_out_works_without_the_cli(session_files, monkeypatch, tmp_path):
    monkeypatch.delenv("PROTON_DRIVE_CLI")
    monkeypatch.setenv("PATH", str(tmp_path / "leer"))
    ProtonLogin().sign_out()
    assert not (session_files / "auth-session.json").exists()


@pytest.mark.parametrize("variables, folder", [
    ({}, "home/.local/share/proton-drive-cli"), ({"XDG_DATA_HOME": "daten"}, "daten/proton-drive-cli")])
def test_proton_session_is_found_where_the_cli_keeps_it(remote, tmp_path, monkeypatch, variables, folder):
    monkeypatch.setenv("PROTON_DRIVE_CREDENTIALS_STORE", "unsafe_file")
    monkeypatch.delenv("PROTON_DRIVE_CACHE_DIR")
    for name in ("XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name, value in variables.items():
        monkeypatch.setenv(name, str(tmp_path / value))
    remote.patch(logout_fails=True)
    session, cache = tmp_path / folder / "auth-session.json", tmp_path / "home/.cache/proton-drive-cli/cache-crypto.sqlite"
    for path in (session, cache):
        path.parent.mkdir(parents=True)
        path.write_text("geheim")
    ProtonLogin().sign_out()
    assert not session.exists() and not cache.exists()


def test_proton_sign_out_with_keyring_needs_the_cli(remote):
    """Liegt die Anmeldung im Schlüsselbund, kommt nur die CLI heran. Scheitert sie, darf nichts nach Erfolg aussehen."""
    ProtonLogin().sign_out()
    with ProtonClient() as client:
        assert client.check_session() is False
    remote.patch(logged_in=True, logout_fails=True)
    with pytest.raises(CloudError) as caught:
        ProtonLogin().sign_out()
    assert "Abmelden" in str(caught.value) and "ENOTFOUND" not in str(caught.value)


def test_session_that_cannot_be_deleted_is_reported(remote, session_files):
    remote.patch(logout_fails=True)
    session_files.chmod(0o500)
    try:
        with pytest.raises(CloudError, match="löschen"):
            ProtonLogin().sign_out()
    finally:
        session_files.chmod(0o700)


def test_filen_sign_out_removes_everything_secret(filen_cloud, tmp_path):
    folder = tmp_path / "filen"
    (folder / ".neu-rest").mkdir()
    (folder / ".neu-rest" / AUTH_FILE).write_text("mit Passwort")
    FilenLogin().sign_out()
    assert list(folder.iterdir()) == []
    with FilenClient() as client:
        assert client.check_session() is False
    FilenLogin().sign_out()  # ein zweites Mal schadet nicht


def test_filen_sign_out_never_touches_a_foreign_login(monkeypatch):
    monkeypatch.delenv("FILEN_CLI_DATA_DIR")
    with pytest.raises(CloudError, match="filen logout"):
        FilenLogin().sign_out()


def test_sign_out_stops_a_waiting_login(login, remote):
    remote.patch(approve=None)
    started(login)
    process = login._process
    login.sign_out()
    assert process.poll() is not None
    assert login.state() == {"state": "idle", "url": None, "message": ""}
