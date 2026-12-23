import json

import pytest

from protonback import __main__ as cli
from protonback import config
from protonback.web.auth import Auth, Throttled

PW = "ein langes Passwort"


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "cfg" / "auth.json"


@pytest.fixture
def auth(path, clock):
    auth = Auth(path, clock)
    auth.set_up(auth.setup_code(), PW)
    return auth


def test_setup_needs_code_and_long_password(path, clock):
    auth = Auth(path, clock)
    assert not auth.ready
    code = auth.setup_code()
    assert code == auth.setup_code() and len(code) == 9
    for wrong, password, text in (("XXXX-XXXX", PW, "Code"), (code, "zu kurz", "10 Zeichen")):
        with pytest.raises(ValueError, match=text):
            auth.set_up(wrong, password)
    assert not auth.ready
    auth.set_up(f" {code.lower().replace('-', '')} ", PW)
    assert auth.ready


def test_setup_only_once(auth):
    with pytest.raises(ValueError, match="schon"):
        auth.set_up(auth.setup_code(), "ein anderes Passwort")
    assert auth.login(PW)


def test_login_and_session_survive_restart(auth, path, clock):
    token = auth.login(PW)
    assert auth.login("falsches Passwort") is None
    again = Auth(path, clock)
    assert again.valid(token) and not again.valid("x") and not again.valid("")
    again.logout(token)
    assert not auth.valid(token)


def test_session_expires_after_30_days(auth, clock):
    token = auth.login(PW)
    clock.now += 30 * 86400 - 1
    assert auth.valid(token)
    clock.now += 2
    assert not auth.valid(token)


def test_change_ends_all_sessions(auth):
    token = auth.login(PW)
    with pytest.raises(ValueError):
        auth.change("kurz")
    auth.change("das neue Passwort")
    assert not auth.valid(token)
    assert auth.login(PW) is None and auth.login("das neue Passwort")


def test_waiting_time_grows_and_resets(auth, clock):
    for _ in range(5):
        assert auth.login("falsches Passwort") is None
    with pytest.raises(Throttled) as caught:
        auth.login(PW)
    assert caught.value.seconds == 1
    for wait in (1, 2, 4):
        clock.now += wait
        assert auth.login("falsches Passwort") is None
        with pytest.raises(Throttled):
            auth.login(PW)
    clock.now += 300
    assert auth.login(PW)
    assert auth.login("falsches Passwort") is None and auth.login(PW)


def test_waiting_time_is_limited(auth, clock):
    for _ in range(30):
        clock.now += 301
        assert auth.login("falsches Passwort") is None
    with pytest.raises(Throttled) as caught:
        auth.login(PW)
    assert caught.value.seconds == 300


def test_guessing_the_code_is_throttled(path, clock):
    auth = Auth(path, clock)
    for _ in range(5):
        with pytest.raises(ValueError):
            auth.set_up("XXXX-XXXX", PW)
    with pytest.raises(Throttled):
        auth.set_up(auth.setup_code(), PW)


def test_file_holds_no_secrets_and_is_private(auth, path):
    token = auth.login(PW)
    text = path.read_text()
    assert PW not in text and token not in text
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(text)["sessions"]


def test_password_command(monkeypatch, capsys):
    path = config.config_dir() / "auth.json"
    running = Auth(path)
    answers = iter([PW, PW, "erstes Passwort", "zweites Passwort"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    assert cli.main(["password"]) == 0
    assert running.ready and running.login(PW)  # der laufende Dienst merkt es sofort
    assert cli.main(["password"]) == 1
    assert "stimmen nicht überein" in capsys.readouterr().err
