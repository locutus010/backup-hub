import http.client
import json
import logging
import socket
import subprocess
import sys
import threading
import time

import pytest

from backup_hub import config
from backup_hub.config import Config, Source, SyncPair
from backup_hub.db import Database
from backup_hub.login import all_logins
from backup_hub.service import Service
from backup_hub.web import api, server
from backup_hub.web.auth import Auth

PW = "ein langes Passwort"


class Client:
    """Kleiner HTTP-Client, der sich wie der Browser verhält."""

    def __init__(self, port):
        self.port, self.cookie = port, None
        self.origin = f"http://127.0.0.1:{port}"

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response, data

    def __call__(self, method, path, body=None, **headers):
        head = {"Cookie": f"bh_session={self.cookie}"} if self.cookie else {}
        if method != "GET":
            head |= {"Content-Type": "application/json", "Origin": self.origin}
            body = json.dumps(body or {})
        head |= {k.replace("_", "-"): v for k, v in headers.items()}
        response, data = self.raw(method, path, body, {k: v for k, v in head.items() if v})
        cookie = response.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";")[0].split("=", 1)[1]
        return response.status, json.loads(data) if data else None


def wait(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "Zeit abgelaufen"
        time.sleep(0.02)


@pytest.fixture
def nas(tmp_path, monkeypatch):
    root = tmp_path / "nas"
    (root / "doku" / "tief").mkdir(parents=True)
    (root / "doku" / "a.txt").write_text("hallo")
    (root / "leer").mkdir()
    monkeypatch.setenv("BACKUP_HUB_NAS_ROOT", str(root))
    monkeypatch.setattr("backup_hub.engine.is_mounted", lambda path: True)
    return root


@pytest.fixture
def fresh(nas, remote):
    """Server ohne Passwort."""
    service, auth = Service(tick_seconds=3600), Auth(config.config_dir() / "auth.json")
    web = server.create_server("127.0.0.1", 0, service, auth, all_logins())
    service.start()
    threading.Thread(target=web.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    client = Client(web.server_address[1])
    client.auth, client.service = auth, service
    yield client
    web.shutdown()
    web.server_close()
    service.stop(5)


@pytest.fixture
def web(fresh):
    assert fresh("POST", "/api/setup", {"code": fresh.auth.setup_code(), "password": PW})[0] == 200
    return fresh


def job(nas, **values):
    return {"kind": "backup", "name": "Doku", "local_path": str(nas / "doku"), "remote_path": "doku",
            "schedule": "manual", "paused": False, "keep_days": 90} | values


def idle(web):
    wait(lambda: all(j["state"] == "idle" for j in web("GET", "/api/status")[1]["jobs"]))


def test_setup_and_login(fresh):
    assert fresh("GET", "/api/state")[1] == {"setup": True, "signed_in": False}
    assert fresh("POST", "/api/setup", {"code": "falsch", "password": PW})[0] == 400
    assert fresh("POST", "/api/setup", {"code": fresh.auth.setup_code(), "password": PW})[0] == 200
    assert fresh("GET", "/api/state")[1] == {"setup": False, "signed_in": True}
    assert fresh("POST", "/api/logout")[0] == 200
    assert fresh("GET", "/api/status")[0] == 401
    assert fresh("POST", "/api/login", {"password": "falsches Passwort"})[0] == 401
    assert fresh("POST", "/api/login", {"password": PW})[0] == 200
    assert fresh("GET", "/api/status")[0] == 200


def test_every_api_address_needs_login(web):
    web.cookie = None
    public = {("GET", "/health"), ("GET", "/api/state"), ("POST", "/api/setup"), ("POST", "/api/login")}
    checked = 0
    for route in api.ROUTES:
        path = route.path.replace("<id>", "0123abcd").replace("<n>", "1")
        if (route.method, route.path) in public:
            assert route.public
            continue
        checked += 1
        assert not route.public
        assert web(route.method, path)[0] == 401, route.path
        assert web(route.method, path, Cookie="bh_session=erfunden")[0] == 401, route.path
    assert checked > 15


def test_cookie_is_protected(web):
    body = json.dumps({"password": PW})
    response, _ = web.raw("POST", "/api/login", body, {"Content-Type": "application/json", "Origin": web.origin})
    cookie = response.getheader("Set-Cookie")
    for part in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=2592000"):
        assert part in cookie


def test_foreign_origin_and_missing_origin_are_rejected(web, nas):
    for origin in ("https://boese.example", "null", None, "http://127.0.0.1:1"):
        assert web("POST", "/api/jobs", job(nas), Origin=origin)[0] == 403
    assert config.load().jobs == []


def test_form_content_type_is_rejected(web, nas):
    for kind in ("application/x-www-form-urlencoded", "text/plain", None):
        assert web("POST", "/api/jobs", job(nas), Content_Type=kind)[0] == 400
    assert config.load().jobs == []


def test_security_headers(web):
    for path in ("/", "/api/state", "/gibtsnicht"):
        response, _ = web.raw("GET", path)
        policy = response.getheader("Content-Security-Policy")
        assert "default-src 'none'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
        assert response.getheader("X-Content-Type-Options") == "nosniff"
        assert response.getheader("Referrer-Policy") == "no-referrer"
        assert "Python" not in (response.getheader("Server") or "")
    assert web.raw("GET", "/api/state")[0].getheader("Cache-Control") == "no-store"


def test_job_lifecycle_over_http(web, nas, remote):
    status, created = web("POST", "/api/jobs", job(nas, schedule="daily 03:00"))
    assert status == 200 and created["schedule_text"] == "Täglich um 03:00"
    path = f"/api/jobs/{created['id']}"
    assert web("POST", f"{path}/check")[0] == 200
    idle(web)
    [shown] = web("GET", "/api/status")[1]["jobs"]
    assert shown["check"]["planned"] == [["hochladen", "a.txt"]] and remote.files == {}
    assert web("POST", f"{path}/run")[0] == 200
    idle(web)
    assert "/my-files/backup/nas/doku/a.txt" in remote.files
    [run] = web("GET", f"/api/runs?job={created['id']}")[1]["runs"]
    assert (run["status"], run["new_count"], run["job_name"], "log_path" in run) == ("ok", 1, "Doku", False)
    assert web("PUT", path, job(nas, name="Papiere", paused=True))[1]["paused"] is True
    assert config.load().job(created["id"]).name == "Papiere"
    assert web("DELETE", path)[0] == 200
    assert web("DELETE", path)[0] == 404 and config.load().jobs == []
    assert (nas / "doku/a.txt").exists() and "/my-files/backup/nas/doku/a.txt" in remote.files
    assert web("GET", "/api/runs")[1]["runs"][0]["job_name"] == "Gelöschter Job"


@pytest.mark.parametrize("change, text", [
    ({"name": " "}, "Name"), ({"schedule": "täglich"}, "Zeitplan"), ({"keep_days": -1}, "negativ"),
    ({"keep_days": "90"}, "Angabe"), ({"keep_days": True}, "Angabe"), ({"paused": "ja"}, "Angabe"),
    ({"name": None}, "Angabe"), ({"kind": "umzug"}, "Art"), ({"local_path": "/etc"}, "liegen"),
    ({"local_path": "FEHLT"}, "gibt es nicht"), ({"remote_path": "../x"}, "Cloud-Ordner"),
    ({"remote_path": "a//b"}, "Cloud-Ordner"), ({"kind": "sync", "remote_path": "x"}, "/my-files/"),
])
def test_invalid_job_returns_german_reason(web, nas, change, text):
    if change.get("local_path") == "FEHLT":
        change = {"local_path": str(nas / "fehlt")}
    status, answer = web("POST", "/api/jobs", job(nas, **change))
    assert status == 400 and text in answer["error"]
    assert config.load().jobs == []


def test_hand_made_mount_setting_survives_edit(web, nas):
    config.save(Config(sources=[Source("Doku", str(nas / "doku"), "doku", require_mount=False, id="0123abcd")]))
    assert web("PUT", "/api/jobs/0123abcd", job(nas, name="Neu"))[0] == 200
    assert config.load().sources[0].require_mount is False


def test_busy_job_returns_409(web, nas, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr("backup_hub.service.execute_job", lambda *a, **k: gate.wait(5) and None)
    _, created = web("POST", "/api/jobs", job(nas))
    assert web("POST", f"/api/jobs/{created['id']}/run")[0] == 200
    status, answer = web("POST", f"/api/jobs/{created['id']}/run")
    gate.set()
    assert status == 409 and "läuft" in answer["error"]


def test_nas_folders_stay_below_root(web, nas, tmp_path):
    (tmp_path / "geheim").mkdir()
    (nas / "link").symlink_to(tmp_path / "geheim")
    (nas / "doku/.backup-hub").mkdir()
    status, answer = web("GET", "/api/folders/nas")
    assert status == 200 and [f["name"] for f in answer["folders"]] == ["doku", "leer"]
    assert (answer["path"], answer["parent"]) == (str(nas), None)
    answer = web("GET", f"/api/folders/nas?path={nas}/doku")[1]
    assert [f["name"] for f in answer["folders"]] == ["tief"] and answer["parent"] == str(nas)
    for path in ("/", "/etc", f"{nas}/../geheim", f"{nas}/link", f"{nas}x", "doku", f"{nas}/a%00b"):
        assert web("GET", f"/api/folders/nas?path={path}")[0] == 400, path


def test_cloud_folders(web, remote):
    remote.folder("/my-files/B/x")
    remote.folder("/my-files/a")
    remote.put("/my-files/datei.txt", "x")
    answer = web("GET", "/api/folders/cloud")[1]
    assert [f["name"] for f in answer["folders"]] == ["a", "B"] and answer["parent"] is None
    assert web("GET", "/api/folders/cloud?path=/my-files/B")[1]["folders"] == [{"name": "x", "path": "/my-files/B/x"}]
    assert web("GET", "/api/folders/cloud?path=/my-files/fehlt")[0] == 404
    assert web("GET", "/api/folders/cloud?path=/shared-with-me")[0] == 400
    assert web("GET", "/api/folders/cloud?path=/my-files/../x")[0] == 400
    remote.patch(logged_in=False)
    status, answer = web("GET", "/api/folders/cloud")
    assert status == 409 and "Proton" in answer["error"]


def test_log_offset(web, tmp_path):
    log = tmp_path / "run.log"
    log.write_text("erste Zeile ü\n" * 30000)
    db = Database(config.state_dir() / "index.sqlite")
    run = db.start_run(str(log), job="x")
    text, offset = "", 0
    for _ in range(3):
        answer = web("GET", f"/api/runs/{run}/log?offset={offset}")[1]
        text, offset = text + answer["text"], answer["next"]
    assert text == log.read_text() and answer["text"] == "" and answer["running"] is True
    log.unlink()
    assert web("GET", f"/api/runs/{run}/log")[1]["text"] == ""
    assert web("GET", "/api/runs/999/log")[0] == 404
    assert web("GET", f"/api/runs/{run}/log?offset=-1")[0] == 400


def test_run_details_and_paging(web):
    db = Database(config.state_dir() / "index.sqlite")
    for i in range(60):
        db.finish_run(db.start_run("x", "sync", "x"), "failed", details='{"deletions": [["auf dem NAS löschen", "a"]]}')
    first = web("GET", "/api/runs")[1]["runs"]
    second = web("GET", f"/api/runs?before={first[-1]['id']}")[1]["runs"]
    assert (len(first), len(second)) == (50, 10)
    assert web("GET", f"/api/runs/{first[0]['id']}")[1]["deletions"] == [["auf dem NAS löschen", "a"]]


def test_settings(web):
    assert web("GET", "/api/settings")[1]["archive_root"] == "/my-files/backup/archive"
    values = {"remote_root": "/my-files/x/nas", "archive_root": "/my-files/x/alt"}
    assert web("PUT", "/api/settings", values)[0] == 200
    assert config.load().archive_root == "/my-files/x/alt"
    for bad in ("/etc", "/my-files/../x", "/my-files/"):
        assert web("PUT", "/api/settings", values | {"archive_root": bad})[0] == 400


def test_password_change(web):
    assert web("POST", "/api/password", {"old": "falsches Passwort", "new": "neues langes Passwort"})[0] == 400
    assert web("POST", "/api/password", {"old": PW, "new": "kurz"})[0] == 400
    assert web("POST", "/api/password", {"old": PW, "new": "neues langes Passwort"})[0] == 200
    assert web("GET", "/api/status")[0] == 200  # dieser Browser bleibt angemeldet
    assert web("POST", "/api/login", {"password": PW})[0] == 401


def test_too_large_body(web):
    assert web("POST", "/api/jobs", {"name": "x" * 70_000})[0] == 413


@pytest.mark.parametrize("body", ["", "{", "[]", "null", '"text"'])
def test_body_must_be_an_object(web, body):
    head = {"Content-Type": "application/json", "Origin": web.origin, "Cookie": f"bh_session={web.cookie}"}
    assert web.raw("POST", "/api/jobs", body, head)[0].status == 400


def test_login_throttling_returns_429(web):
    for _ in range(5):
        web("POST", "/api/login", {"password": "falsches Passwort"})
    body = json.dumps({"password": PW})
    response, _ = web.raw("POST", "/api/login", body, {"Content-Type": "application/json", "Origin": web.origin})
    assert response.status == 429 and int(response.getheader("Retry-After")) >= 1


def test_unexpected_error_hides_details(web, monkeypatch, caplog):
    def broken():
        raise RuntimeError("inneres Geheimnis")

    monkeypatch.setattr(web.service, "status", broken)
    with caplog.at_level(logging.ERROR):
        status, answer = web("GET", "/api/status")
    assert status == 500 and "Geheimnis" not in json.dumps(answer) and "Geheimnis" in caplog.text


def test_static_files_cannot_escape(web):
    assert web.raw("GET", "/")[0].status == 200
    for path in ("/../api.py", "/static/../../api.py", "/%2e%2e/api.py", "/app.py", "/__init__.py"):
        assert web.raw("GET", path)[0].status == 404


def test_wrong_method_and_unknown_address(web):
    assert web("GET", "/api/gibtsnicht")[0] == 404
    assert web("DELETE", "/api/status")[0] == 404
    assert web.raw("GET", "/health")[1] == b'{"ok": true}'


def test_proton_login_over_http(web, remote):
    remote.patch(logged_in=False)
    assert web("POST", "/api/proton/login")[0] == 200
    wait(lambda: web("GET", "/api/proton")[1]["login"]["url"])
    remote.patch(approve=True)
    wait(lambda: web("GET", "/api/proton")[1]["login"]["state"] == "connected")
    wait(lambda: web("GET", "/api/proton")[1]["connection"]["connected"])


def test_sync_job_and_approval(web, nas, remote):
    for i in range(12):
        (nas / f"doku/f{i}").write_text(str(i))
    _, created = web("POST", "/api/jobs", job(nas, kind="sync", remote_path="/my-files/S"))
    path = f"/api/jobs/{created['id']}"
    web("POST", f"{path}/run")
    idle(web)
    for i in range(12):
        (nas / f"doku/f{i}").unlink()
    web("POST", f"{path}/run")
    idle(web)
    [shown] = web("GET", "/api/status")[1]["jobs"]
    assert shown["blocked_run"] and len(remote.files) == 13
    assert web("POST", f"{path}/run", {"approved_run": shown["blocked_run"] - 1})[0] == 400
    assert web("POST", f"{path}/run", {"approved_run": shown["blocked_run"]})[0] == 200
    idle(web)
    assert list(remote.files) == ["/my-files/S/a.txt"]
    assert isinstance(config.load().job(created["id"]), SyncPair)


def test_web_command_needs_nas_root(monkeypatch, capsys):
    from backup_hub import __main__ as cli
    monkeypatch.delenv("BACKUP_HUB_NAS_ROOT", raising=False)
    assert cli.main(["web"]) == 1
    assert "BACKUP_HUB_NAS_ROOT" in capsys.readouterr().err


def test_service_stops_cleanly_on_sigterm(nas, remote, tmp_path):
    """Echter Prozess wie im Container: startet, nennt den Code, endet auf SIGTERM."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "backup_hub", "web", "--port", str(port)],
                               stderr=subprocess.PIPE, text=True)
    try:
        lines = [process.stderr.readline() for _ in range(2)]
        assert "Einmalcode" in lines[1]
        assert Client(port)("GET", "/health")[1] == {"ok": True}
        assert config.config_dir().stat().st_mode & 0o777 == 0o700
        process.terminate()
        assert process.wait(10) == 0
    finally:
        process.kill()
        process.stderr.close()


@pytest.fixture
def saved(web, nas):
    """Job mit einer alten Fassung von a.txt."""
    web.job = web("POST", "/api/jobs", job(nas))[1]["id"]
    for text in ("hallo", "neuer Text"):
        (nas / "doku" / "a.txt").write_text(text)
        assert web("POST", f"/api/jobs/{web.job}/run")[0] == 200
        idle(web)
    return web


def test_files_and_history(saved):
    status, answer = saved("GET", f"/api/jobs/{saved.job}/files?path=")
    assert status == 200 and answer["path"] == ""
    assert [(e["name"], e["versions"], e["deleted"]) for e in answer["entries"]] == [("a.txt", 1, False)]
    versions = saved("GET", f"/api/jobs/{saved.job}/history?path=a.txt")[1]["versions"]
    assert [v["size"] for v in versions] == [10, 5]
    assert saved("GET", f"/api/jobs/{saved.job}/history?path=../a.txt")[0] == 400
    assert saved("GET", f"/api/jobs/{saved.job}/files?path=nie")[0] == 404
    assert saved("GET", "/api/jobs/gibtsnicht/files")[0] == 404


def download(web, query):
    return web.raw("GET", f"/api/jobs/{web.job}/download?{query}", headers={"Cookie": f"bh_session={web.cookie}"})


def test_download_and_restore(saved, nas):
    version = saved("GET", f"/api/jobs/{saved.job}/history?path=a.txt")[1]["versions"][1]["id"]
    response, data = download(saved, f"path=a.txt&version={version}")
    assert (response.status, data) == (200, b"hallo")
    assert response.getheader("Content-Type") == "application/octet-stream"
    assert response.getheader("Content-Disposition") == "attachment; filename*=UTF-8''a.txt"
    assert response.getheader("Cache-Control") == "no-store"
    assert download(saved, "path=a.txt")[1] == b"neuer Text"
    assert download(saved, "path=a.txt&version=x")[0].status == 400
    status, answer = saved("POST", f"/api/jobs/{saved.job}/restore", {"path": "a.txt", "version": version})
    assert status == 200 and (nas / "doku" / answer["path"]).read_text() == "hallo"
    assert saved("POST", f"/api/jobs/{saved.job}/restore", {"path": "a.txt", "version": "x"})[0] == 400


def test_download_header_with_hostile_name(web, nas, remote):
    web.job = web("POST", "/api/jobs", job(nas, kind="sync", remote_path="/my-files/Ab"))[1]["id"]
    remote.put('/my-files/Ab/ü "x";\r\nSet-Cookie: a=b.html', "x")
    response, _ = download(web, "path=%C3%BC%20%22x%22%3B%0D%0ASet-Cookie%3A%20a%3Db.html")
    assert response.status == 200 and response.getheader("Set-Cookie") is None
    assert response.getheader("Content-Disposition") == \
        "attachment; filename*=UTF-8''%C3%BC%20%22x%22%3B%0D%0ASet-Cookie%3A%20a%3Db.html"
    assert response.getheader("Content-Type") == "application/octet-stream"


def test_download_without_space_is_refused(saved, monkeypatch):
    monkeypatch.setattr("backup_hub.browse.RESERVE", 1 << 62)
    response, data = download(saved, "path=a.txt")
    assert response.status == 507 and "Platz" in json.loads(data)["error"]


def test_temporary_downloads_are_removed(saved, nas):
    folder = config.state_dir() / "downloads"
    download(saved, "path=a.txt")
    download(saved, "path=nie.txt")
    wait(lambda: not list(folder.iterdir()))
    (folder / "rest").mkdir()
    (folder / "rest" / "x").write_text("vom letzten Absturz")
    server.create_server("127.0.0.1", 0, saved.service, saved.auth, all_logins()).server_close()
    assert not list(folder.iterdir())


def test_trash_and_put_back(web, nas):
    web.job = web("POST", "/api/jobs", job(nas, kind="sync", remote_path="/my-files/Ab"))[1]["id"]
    place = nas / "doku/.backup-hub/papierkorb/2026-12-01_03-00-00"
    place.mkdir(parents=True)
    (place / "x.txt").write_text("x")
    [item] = web("GET", f"/api/jobs/{web.job}/trash")[1]["files"]
    assert item == {"stamp": "2026-12-01_03-00-00", "relpath": "x.txt", "size": 1}
    body = {"stamp": item["stamp"], "path": "x.txt"}
    assert web("POST", f"/api/jobs/{web.job}/put-back", body) == (200, {"path": "x.txt"})
    assert (nas / "doku/x.txt").read_text() == "x"
    assert web("POST", f"/api/jobs/{web.job}/put-back", body)[0] == 404


def test_web_explains_unwritable_config(nas, capsys, monkeypatch):
    from backup_hub import __main__
    monkeypatch.setattr("os.access", lambda path, mode: False)  # etwa von Docker als root angelegt
    monkeypatch.setattr(__main__, "create_server", lambda *args: pytest.fail("darf nicht starten"))
    assert __main__.main(["web"]) == 1
    assert "chown" in capsys.readouterr().err


def test_web_creates_home_and_temporary_folder(nas, tmp_path, monkeypatch):
    """Im Container gibt es beide erst, wenn /config eingebunden ist."""
    from backup_hub import __main__
    monkeypatch.setenv("HOME", str(tmp_path / "neu/home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "neu/tmp"))
    monkeypatch.setattr(__main__, "create_server", lambda *args: (_ for _ in ()).throw(OSError("belegt")))
    assert __main__.main(["web"]) == 1
    assert (tmp_path / "neu/home").is_dir() and (tmp_path / "neu/tmp").is_dir()


def test_broken_config_is_explained_everywhere(saved):
    config.config_path().write_text("[general\nkaputt")
    assert "ungültig" in saved("GET", "/api/status")[1]["config_error"]
    for path in ("/api/settings", f"/api/jobs/{saved.job}/files"):
        status, answer = saved("GET", path)
        assert status == 400 and "Konfiguration ungültig" in answer["error"]
    assert saved("GET", "/api/runs")[1]["runs"][0]["job_name"] == "Unbekannter Job"
