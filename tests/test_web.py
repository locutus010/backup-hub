import hashlib
import http.client
import json
import logging
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backup_hub import clis, config
from backup_hub.cloud import CloudError
from backup_hub.config import Config, Source, SyncPair
from backup_hub.db import Database
from backup_hub.login import all_logins
from backup_hub.service import Service
from backup_hub.web import api, server
from backup_hub.web.auth import Auth
from tests.conftest import FAKE_FILEN, FILEN_ACCOUNT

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
        path = route.path.replace("<id>", "0123abcd").replace("<n>", "1").replace("<cloud>", "filen")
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
    ({"kind": "sync", "remote_path": "/my-files/x", "trash_days": -1}, "NAS-Papierkorb"),
    ({"kind": "sync", "remote_path": "/my-files/x", "trash_days": 99999}, "NAS-Papierkorb"),
    ({"kind": "sync", "remote_path": "/my-files/x", "trash_days": "7"}, "Angabe"),
    ({"kind": "sync", "remote_path": "/my-files/x", "trash_days": 1.5}, "Angabe"),
])
def test_invalid_job_returns_german_reason(web, nas, change, text):
    if change.get("local_path") == "FEHLT":
        change = {"local_path": str(nas / "fehlt")}
    status, answer = web("POST", "/api/jobs", job(nas, **change))
    assert status == 400 and text in answer["error"]
    assert config.load().jobs == []


def test_trash_days_of_a_sync(web, nas):
    sync = job(nas, kind="sync", remote_path="/my-files/Doku")
    status, created = web("POST", "/api/jobs", sync)
    assert status == 200 and created["trash_days"] == 30  # ohne Angabe
    path = f"/api/jobs/{created['id']}"
    assert web("PUT", path, sync | {"trash_days": 7})[1]["trash_days"] == 7
    assert web("PUT", path, sync | {"name": "Papiere"})[1]["trash_days"] == 7  # eine Seite von vor dem Update kennt das Feld nicht
    assert web("PUT", path, sync | {"trash_days": 0})[1]["trash_days"] == 0
    assert config.load().sync[0].trash_days == 0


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
    answer = web("GET", "/api/folders/cloud?cloud=proton")[1]
    assert [f["name"] for f in answer["folders"]] == ["a", "B"] and answer["parent"] is None
    assert web("GET", "/api/folders/cloud?cloud=proton&path=/my-files/B")[1]["folders"] == [{"name": "x", "path": "/my-files/B/x"}]
    assert web("GET", "/api/folders/cloud?cloud=proton&path=/my-files/fehlt")[0] == 404
    assert web("GET", "/api/folders/cloud?cloud=proton&path=/shared-with-me")[0] == 400
    assert web("GET", "/api/folders/cloud?cloud=proton&path=/my-files/../x")[0] == 400
    remote.patch(logged_in=False)
    status, answer = web("GET", "/api/folders/cloud?cloud=proton")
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


def test_settings(web, nas):
    assert web("GET", "/api/settings")[1] == {"nas_root": str(nas)}
    assert web("GET", "/api/clouds")[1]["proton"]["archive_root"] == "/my-files/backup/alte-versionen"
    values = {"remote_root": "/my-files/x/nas", "archive_root": "/my-files/x/alt", "deleted_root": "/my-files/x/weg"}
    assert web("PUT", "/api/clouds/proton/settings", values)[0] == 200
    assert web("PUT", "/api/clouds/filen/settings", {"remote_root": "/x/nas", "archive_root": "/x/alt/", "deleted_root": "/x/weg/"})[0] == 200
    cfg = config.load()
    assert cfg.roots("proton") == config.Roots("/my-files/x/nas", "/my-files/x/alt", "/my-files/x/weg")
    assert cfg.filen == config.Roots("/x/nas", "/x/alt", "/x/weg")
    shown = web("GET", "/api/clouds")[1]["filen"]
    assert (shown["archive_root"], shown["deleted_root"]) == ("/x/alt", "/x/weg")
    for bad in ("/etc", "/my-files/../x", "/my-files/"):
        assert web("PUT", "/api/clouds/proton/settings", values | {"archive_root": bad})[0] == 400
        assert web("PUT", "/api/clouds/proton/settings", values | {"deleted_root": bad})[0] == 400
    assert web("PUT", "/api/clouds/filen/settings", {"remote_root": "x", "archive_root": "/x/alt", "deleted_root": "/x/weg"})[0] == 400


def test_order_of_jobs(web, nas):
    first = web("POST", "/api/jobs", job(nas))[1]["id"]
    second = web("POST", "/api/jobs", job(nas, name="Leer", local_path=str(nas / "leer"), remote_path="leer"))[1]["id"]
    ids = lambda: [j["id"] for j in web("GET", "/api/status")[1]["jobs"]]
    assert ids() == [first, second]
    assert web("PUT", "/api/order", {"jobs": [second, first]})[0] == 200
    assert ids() == [second, first]
    # Eine alte Seite kennt neue Jobs nicht und nennt vielleicht gelöschte: Es geht nichts verloren.
    assert web("PUT", "/api/order", {"jobs": ["0123abcd", first, first]})[0] == 200
    assert ids() == [first, second]
    for bad in (None, "x", [1], [[first]]):
        assert web("PUT", "/api/order", {"jobs": bad})[0] == 400
    assert ids() == [first, second]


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
    assert web("POST", "/api/clouds/proton/login")[0] == 200
    wait(lambda: web("GET", "/api/clouds")[1]["proton"]["login"]["url"])
    remote.patch(approve=True)
    wait(lambda: web("GET", "/api/clouds")[1]["proton"]["login"]["state"] == "connected")
    wait(lambda: web("GET", "/api/clouds")[1]["proton"]["connection"]["connected"])


@pytest.mark.parametrize("cloud", ["proton", "filen"])
def test_logout_over_http(web, remote, filen_cloud, tmp_path, cloud):
    connected = lambda: web("GET", "/api/clouds")[1][cloud]["connection"]["connected"]
    wait(connected)
    assert web("POST", f"/api/clouds/{cloud}/logout") == (200, {})
    wait(lambda: connected() is False)  # gleich neu geprüft
    assert web("GET", "/api/status")[0] == 200  # in der Oberfläche bleibt man angemeldet
    assert (tmp_path / "filen" / ".filen-cli-auth-config").exists() is (cloud == "proton")


def test_logout_waits_for_running_jobs(web, filen_cloud, tmp_path, monkeypatch):
    monkeypatch.setattr(web.service, "uses", lambda cloud: cloud == "filen")
    status, answer = web("POST", "/api/clouds/filen/logout")
    assert status == 409 and "läuft ein Job" in answer["error"]
    assert (tmp_path / "filen" / ".filen-cli-auth-config").exists()


def test_failed_logout_is_explained(web, remote):
    remote.patch(logout_fails=True)
    status, answer = web("POST", "/api/clouds/proton/logout")
    assert status == 502 and "Abmelden" in answer["error"]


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
    for path in ("/api/clouds", f"/api/jobs/{saved.job}/files"):
        status, answer = saved("GET", path)
        assert status == 400 and "Konfiguration ungültig" in answer["error"]
    assert saved("GET", "/api/runs")[1]["runs"][0]["job_name"] == "Unbekannter Job"


# --- Beide Clouds

NEW = [("GET", "/api/clouds"), *(("POST", f"/api/clouds/filen/{end}") for end in
                                 ("cli", "cli/latest", "cli/rollback", "login", "cancel", "logout")),
       ("PUT", "/api/clouds/filen/settings")]


def test_clouds_need_session_and_origin(web):
    for method, path in NEW:
        assert web(method, path, Cookie="bh_session=erfunden")[0] == 401
        if method != "GET":
            assert web(method, path, Origin="http://boese.example")[0] == 403
    assert {(r.method, r.path.replace("<cloud>", "filen")) for r in api.ROUTES if "clouds" in r.path} == set(NEW)


def test_unknown_cloud_is_404(web):
    for method, path in NEW[1:]:
        assert web(method, path.replace("filen", "dropbox"))[0] == 404


@pytest.fixture
def offers(monkeypatch, tmp_path):
    """Zwei Fassungen der Filen-CLI, die ohne Netz geladen werden."""
    monkeypatch.delenv("FILEN_CLI")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    program = Path(FAKE_FILEN).read_bytes()
    digest = hashlib.sha256(program).hexdigest()

    def download(release, target):
        if release.version == "6.6.6":
            raise CloudError("Prüfsumme stimmt nicht.")
        target.write_bytes(program)

    offers = {"latest": "0.0.37"}
    monkeypatch.setattr(clis, "_download", download)
    monkeypatch.setattr(clis, "tested", lambda cloud: clis.Release("0.0.36", "https://x", "sha256", digest))
    monkeypatch.setattr(clis, "latest", lambda cloud: clis.Release(offers["latest"], "https://x", "sha256", digest))
    return offers


def filen(web):
    return web("GET", "/api/clouds")[1]["filen"]


def test_cli_is_loaded_and_switched_back(web, offers, filen_cloud):
    assert filen(web)["cli"]["source"] == "none" and web("GET", "/api/status")[1]["clouds"]["filen"]["cli"] is False
    assert web("POST", "/api/clouds/filen/cli/rollback")[0] == 409
    assert web("POST", "/api/clouds/filen/cli", {"version": "tested"})[0] == 200
    wait(lambda: filen(web)["cli"]["version"] == "0.0.36" and filen(web)["install"]["state"] == "idle")
    wait(lambda: filen(web)["connection"]["connected"])  # gleich neu geprüft
    assert web("GET", "/api/status")[1]["clouds"]["filen"]["cli"] is True
    assert web("POST", "/api/clouds/filen/cli/latest") == (200, {"version": "0.0.37", "tested": False})
    assert web("POST", "/api/clouds/filen/cli", {"version": "latest", "number": "0.0.37"})[0] == 200
    wait(lambda: filen(web)["cli"]["version"] == "0.0.37" and filen(web)["install"]["state"] == "idle")
    assert web("POST", "/api/clouds/filen/cli/rollback")[0] == 200
    assert (filen(web)["cli"]["version"], filen(web)["cli"]["previous"]) == ("0.0.36", "0.0.37")


def test_only_the_shown_version_is_installed(web, offers):
    body = {"version": "latest", "number": "0.0.37"}
    assert web("POST", "/api/clouds/filen/cli", body)[0] == 409  # noch gar nicht gesucht
    web("POST", "/api/clouds/filen/cli/latest")
    offers["latest"] = "0.0.38"
    web("POST", "/api/clouds/filen/cli/latest")  # etwa in einem zweiten Browserfenster
    assert web("POST", "/api/clouds/filen/cli", body)[0] == 409
    assert web("POST", "/api/clouds/filen/cli", {"version": "irgendeine"})[0] == 400
    assert filen(web)["cli"]["source"] == "none"


def test_failed_download_is_explained(web, offers):
    offers["latest"] = "6.6.6"
    web("POST", "/api/clouds/filen/cli/latest")
    web("POST", "/api/clouds/filen/cli", {"version": "latest", "number": "6.6.6"})
    wait(lambda: filen(web)["install"]["state"] == "failed")
    assert filen(web)["install"]["message"] == "Prüfsumme stimmt nicht."


def test_cli_change_waits_for_running_job(web, nas, offers, monkeypatch):
    monkeypatch.setattr(web.service, "uses", lambda cloud: cloud == "filen")
    for path, body in (("cli", {"version": "tested"}), ("cli/rollback", {})):
        status, answer = web("POST", f"/api/clouds/filen/{path}", body)
        assert status == 409 and "Filen" in answer["error"]


def test_service_knows_which_cloud_is_in_use(web, nas, remote, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr("backup_hub.service.execute_job", lambda *a, **k: release.wait(10) and 1 / 0)
    path = f"/api/jobs/{web('POST', '/api/jobs', job(nas))[1]['id']}"
    assert not web.service.uses("proton")
    web("POST", f"{path}/run")
    wait(lambda: web.service.uses("proton"))
    assert not web.service.uses("filen")
    release.set()
    wait(lambda: not web.service.uses("proton"))


@pytest.mark.parametrize("body", [{}, {"email": "", "password": "x"}, {"email": "a@example.invalid", "password": ""},
                                  {"email": "a@example.invalid", "password": 5},
                                  {"email": "a@example.invalid", "password": "x\0y"},
                                  {"email": "a@example.invalid", "password": "x", "code": 1},
                                  {"email": "a@example.invalid", "password": "x" * 2000}])
def test_filen_login_body_is_checked(web, filen_cloud, body):
    assert web("POST", "/api/clouds/filen/login", body)[0] == 400
    assert filen(web)["login"]["state"] == "idle"


def test_filen_login_is_not_logged(web, filen_cloud, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    (tmp_path / "filen/.filen-cli-auth-config").unlink()
    assert web("POST", "/api/clouds/filen/login", FILEN_ACCOUNT | {"password": "falsch-geheim"})[0] == 200
    wait(lambda: filen(web)["login"]["state"] == "failed")
    assert web("POST", "/api/clouds/filen/login", FILEN_ACCOUNT)[0] == 200
    wait(lambda: filen(web)["connection"]["connected"])
    assert filen(web)["login"]["state"] == "connected"
    for secret in ("falsch-geheim", *FILEN_ACCOUNT.values()):
        assert secret not in caplog.text + json.dumps(web("GET", "/api/clouds")[1])


def test_job_with_filen(web, nas, remote, filen_cloud):
    status, created = web("POST", "/api/jobs", job(nas, cloud="filen"))
    assert (status, created["cloud"]) == (200, "filen")
    path = f"/api/jobs/{created['id']}"
    web("POST", f"{path}/run")
    wait(lambda: filen_cloud.files)
    idle(web)
    assert "/backup/nas/doku/a.txt" in filen_cloud.files and remote.files == {}
    assert "a.txt" in [e["name"] for e in web("GET", f"{path}/files")[1]["entries"]]
    assert web("PUT", path, job(nas, name="Neu"))[1]["cloud"] == "filen"  # ohne Angabe bleibt sie
    assert web("PUT", path, job(nas, cloud="proton"))[0] == 400
    assert web("POST", "/api/jobs", job(nas, cloud="dropbox"))[0] == 400
    assert web("POST", "/api/jobs", job(nas, cloud=5))[0] == 400
    assert web("POST", "/api/jobs", job(nas, remote_path="anders"))[1]["cloud"] == "proton"


def test_folders_per_cloud(web, remote, filen_cloud):
    remote.folder("/my-files/P")
    filen_cloud.folder("/F/innen")
    listed = web("GET", "/api/folders/cloud?cloud=proton")[1]
    assert (listed["path"], listed["parent"], [f["path"] for f in listed["folders"]]) == ("/my-files", None, ["/my-files/P"])
    top = web("GET", "/api/folders/cloud?cloud=filen")[1]
    assert top == {"path": "/", "parent": None, "folders": [{"name": "F", "path": "/F"}]}
    below = web("GET", "/api/folders/cloud?cloud=filen&path=/F")[1]
    assert below == {"path": "/F", "parent": "/", "folders": [{"name": "innen", "path": "/F/innen"}]}
    assert web("GET", "/api/folders/cloud?cloud=filen&path=/F/innen")[1]["parent"] == "/F"
    for bad in ("cloud=filen&path=/F/../x", "cloud=filen&path=F", "cloud=filen&path=//F", "cloud=proton&path=/F",
                "cloud=dropbox", ""):
        assert web("GET", f"/api/folders/cloud?{bad}")[0] == 400, bad


def test_errors_name_the_right_cloud(web, remote, filen_cloud):
    filen_cloud.patch(expired=True)
    assert web("GET", "/api/folders/cloud?cloud=filen") == (409, {"error": "Filen ist nicht verbunden."})
    filen_cloud.patch(expired=False, offline=True)
    status, answer = web("GET", "/api/folders/cloud?cloud=filen")
    assert status == 502 and answer["error"].startswith("Filen antwortet nicht wie erwartet")
    remote.patch(logged_in=False)
    assert web("GET", "/api/folders/cloud?cloud=proton") == (409, {"error": "Proton ist nicht verbunden."})


def test_missing_cli_points_to_the_settings(web, monkeypatch, filen_cloud, tmp_path):
    monkeypatch.delenv("FILEN_CLI")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    status, answer = web("GET", "/api/folders/cloud?cloud=filen")
    assert status == 409 and "Einstellungen" in answer["error"] and "antwortet nicht" not in answer["error"]


def test_status_names_both_clouds(web, remote, filen_cloud):
    wait(lambda: all(c["connected"] for c in web("GET", "/api/status")[1]["clouds"].values()))
    assert web("GET", "/api/status")[1]["clouds"] == {
        "proton": {"label": "Proton Drive", "connected": True, "message": "", "cli": True},
        "filen": {"label": "Filen", "connected": True, "message": "", "cli": True}}


# --- Platten

def disk_job(nas, disk, **values):
    return job(nas, name="Offline", cloud="disk", disk=disk) | values


def test_disk_job_over_http(web, nas, slot):
    slot("usb")
    [new] = web("GET", "/api/status")[1]["disks"]["found"]
    assert (new["name"], new["id"]) == ("usb", "")
    status, disk = web("POST", "/api/disks", {"name": "usb"})
    assert status == 200 and disk == {"id": disk["id"], "name": "usb"} and len(disk["id"]) == 16
    status, created = web("POST", "/api/jobs", disk_job(nas, disk["id"], schedule="connect"))
    assert status == 200 and (created["disk_name"], created["schedule_text"], created["present"]) == ("usb", "Bei jedem Anschließen", True)
    path = f"/api/jobs/{created['id']}"
    assert web("POST", f"{path}/check")[0] == 200
    idle(web)
    assert web("GET", "/api/status")[1]["jobs"][0]["check"]["planned"] == [["kopieren", "a.txt"]]
    assert web("POST", f"{path}/run")[0] == 200
    idle(web)
    copy = slot.root / "usb/backup-hub/aktuell/doku/a.txt"
    assert copy.read_text() == (nas / "doku/a.txt").read_text()
    assert [e["name"] for e in web("GET", f"{path}/files")[1]["entries"]] == ["a.txt"]
    [version] = web("GET", f"{path}/history?path=a.txt")[1]["versions"]
    assert version["kind"] == "current"
    assert web.raw("GET", f"{path}/download?path=a.txt", headers={"Cookie": f"bh_session={web.cookie}"})[1] == copy.read_bytes()
    # Umbenennen und Zeitplan ändern geht auch ohne die Platte, sie bleibt dieselbe.
    slot.unplug("usb")
    status, changed = web("PUT", path, job(nas, name="Neu", schedule="manual"))
    assert status == 200 and (changed["cloud"], changed["disk"], changed["disk_name"]) == ("disk", disk["id"], "usb")
    for end in ("run", "check"):
        status, answer = web("POST", f"{path}/{end}")
        assert status == 409 and "nicht angeschlossen" in answer["error"]
    status, answer = web("GET", f"{path}/files")
    assert status == 409 and answer["error"] == "Die Platte „usb“ ist nicht angeschlossen."


@pytest.mark.parametrize("body, text", [({"name": "fehlt"}, "nicht angeschlossen"), ({"name": "../x"}, "nicht angeschlossen"), ({}, "Angabe")])
def test_disk_that_cannot_be_set_up(web, slot, body, text):
    status, answer = web("POST", "/api/disks", body)
    assert status in (400, 409) and text in answer["error"]


def test_disk_job_needs_a_connected_disk(web, nas, slot):
    for disk in ("", "f" * 16, None):
        status, answer = web("POST", "/api/jobs", disk_job(nas, disk))
        assert status in (400, 409), answer
    status, answer = web("POST", "/api/jobs", disk_job(nas, "f" * 16, kind="sync", remote_path="/x"))
    assert status == 400 and "Sync" in answer["error"]
    assert config.load().jobs == []


def test_a_disk_is_no_cloud(web, slot):
    assert set(web("GET", "/api/clouds")[1]) == set(web("GET", "/api/status")[1]["clouds"]) == {"proton", "filen"}
    for method, path in NEW[1:]:
        assert web(method, path.replace("filen", "disk"))[0] == 404
    assert web("GET", "/api/folders/cloud?cloud=disk")[0] == 400


def photo_job(nas, **values):
    return {"kind": "photos", "name": "Handy", "local_path": str(nas / "leer"), "schedule": "manual", "paused": False, "cloud": "proton"} | values


def test_photo_job_from_start_to_finish(web, nas, remote):
    remote.photo("u1", "a.jpg", "bild")
    code, made = web("POST", "/api/jobs", photo_job(nas))
    assert (code, made["kind"], made["cloud"]) == (200, "photos", "proton")
    web("POST", f"/api/jobs/{made['id']}/check"), idle(web)
    check = web("GET", "/api/status")[1]["jobs"][0]["check"]
    assert check["planned"] == [["laden", "2026/2026-12/a.jpg"]] and not (nas / "leer" / "2026").exists()
    web("POST", f"/api/jobs/{made['id']}/run"), idle(web)
    assert (nas / "leer" / "2026" / "2026-12" / "a.jpg").read_text() == "bild"
    [run] = web("GET", "/api/runs")[1]["runs"]
    assert (run["mode"], run["status"], run["new_count"], run["job_name"]) == ("photos", "ok", 1, "Handy")
    log = web("GET", f"/api/runs/{run['id']}/log")[1]["text"]
    assert "Geladen: 2026/2026-12/a.jpg" in log
    code, changed = web("PUT", f"/api/jobs/{made['id']}", photo_job(nas, name="Neu", schedule="daily 04:00"))
    assert (code, changed["name"], changed["id"]) == (200, "Neu", made["id"])
    assert web("PUT", f"/api/jobs/{made['id']}", job(nas))[0] == 400  # die Art bleibt
    assert web("DELETE", f"/api/jobs/{made['id']}")[0] == 200
    assert (nas / "leer" / "2026" / "2026-12" / "a.jpg").exists()


def test_photo_job_has_no_cloud_files(web, nas, remote):
    made = web("POST", "/api/jobs", photo_job(nas))[1]["id"]
    for method, path in (("GET", "files"), ("GET", "history?path=a"), ("GET", "download?path=a"), ("POST", "restore"), ("GET", "trash")):
        code, answer = web(method, f"/api/jobs/{made}/{path}", {"path": "a"} if method == "POST" else None)
        assert code == 400 and "error" in answer, path


def test_photo_job_needs_the_right_cloud_and_a_writable_folder(web, nas, remote):
    code, answer = web("POST", "/api/jobs", photo_job(nas, cloud="filen"))
    assert code == 400 and "geht mit Filen nicht" in answer["error"]
    (nas / "leer").chmod(0o500)
    try:
        code, answer = web("POST", "/api/jobs", photo_job(nas))
        assert code == 400 and ":ro" in answer["error"]
    finally:
        (nas / "leer").chmod(0o700)
    assert config.load().jobs == []


def test_clouds_say_who_has_photos(web):
    found = web("GET", "/api/clouds")[1]
    assert (found["proton"]["photos"], found["filen"]["photos"]) == (True, False)


def test_backup_with_several_folders(web, nas, remote):
    (nas / "b" / "doku").mkdir(parents=True), (nas / "b" / "doku" / "b.txt").write_text("b")
    rows = lambda *names: [{"path": str(nas / path), "name": name} for path, name in names]
    made = web("POST", "/api/jobs", job(nas, folders=rows(("doku", None), ("b/doku", None)), schedule="daily 03:00"))[1]
    assert (made["local_path"], made["folder"], made["more"]) == (str(nas / "doku"), "doku", [{"path": str(nas / "b" / "doku"), "name": "doku (2)"}])
    web("POST", f"/api/jobs/{made['id']}/run"), idle(web)
    assert "/my-files/backup/nas/doku/doku (2)/b.txt" in remote.files
    (nas / "b" / "doku" / "b.txt").unlink()
    code, answer = web("POST", f"/api/jobs/{made['id']}/restore", {"path": "doku (2)/b.txt"})
    assert (code, answer["place"]) == (200, str(nas / "b" / "doku" / "b.txt")) and (nas / "b" / "doku" / "b.txt").read_text() == "b"
    code, changed = web("PUT", f"/api/jobs/{made['id']}", job(nas, folders=rows(("b/doku", "doku (2)"))))
    assert (code, changed["folder"], changed["more"]) == (200, "doku (2)", [])
    # Ohne „folders" gilt local_path für den ersten Ordner, die übrigen bleiben.
    code, same = web("PUT", f"/api/jobs/{made['id']}", job(nas, name="Neu", local_path=str(nas / "b" / "doku")))
    assert (code, same["folder"], same["name"]) == (200, "doku (2)", "Neu")


@pytest.mark.parametrize("folders, text", [
    ([], "folders"), ("x", "folders"), ([{"path": 5, "name": None}], "folders"), ([{"path": "", "name": None}], "folders"), ([{"path": "/etc"}], "folders"),
    ([{"path": "/etc", "name": None}], "liegen"), ([{"path": "NAS/doku", "name": None}, {"path": "NAS/fehlt", "name": None}], "gibt es nicht"),
    ([{"path": "NAS/doku", "name": None}, {"path": "NAS/doku/tief", "name": None}], "überschneiden"),
])
def test_bad_folders_are_explained(web, nas, folders, text):
    folders = json.loads(json.dumps(folders).replace("NAS", str(nas)))
    code, answer = web("POST", "/api/jobs", job(nas, folders=folders))
    assert code == 400 and text in answer["error"]
    assert config.load().jobs == []
