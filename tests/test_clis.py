"""CLIs laden und umschalten, gegen einen lokalen Server statt gegen Proton und GitHub."""
import hashlib
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from backup_hub import clis, config
from backup_hub.clis import Release
from backup_hub.cloud import CliMissing, CloudError

GOOD = b"#!/bin/sh\nexit 0\n"


@pytest.fixture
def web():
    """Liefert die Inhalte aus web.pages; web.cut bricht nach so vielen Bytes ab."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            answer = server.pages.get(self.path)
            if isinstance(answer, str):
                self.send_response(302)
                self.send_header("Location", answer)
                self.end_headers()
                return
            self.send_response(200 if answer is not None else 404)
            self.send_header("Content-Length", str(len(answer or b"")))
            self.end_headers()
            self.wfile.write((answer or b"")[:server.cut])

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.pages, server.cut = {}, None
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def managed(monkeypatch, tmp_path):
    for name in ("PROTON_DRIVE_CLI", "FILEN_CLI"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(clis, "SCHEMES", ("https", "http"))


def offer(web, version, content=GOOD, digest=None):
    web.pages[f"/{version}"] = content
    return Release(version, f"{web.url}/{version}", "sha256", digest or hashlib.sha256(content).hexdigest())


def folder(cloud="filen"):
    return config.config_dir() / "cli" / cloud


def test_install_verifies_and_activates(web):
    clis.install("filen", offer(web, "0.0.36"))
    path = clis.binary("filen")
    assert path == str(folder() / "aktiv" / "filen")
    assert os.stat(path).st_mode & 0o777 == 0o755 and open(path, "rb").read() == GOOD
    assert clis.state("filen") == {"source": "managed", "version": "0.0.36", "previous": None, "tested": "0.0.36"}


@pytest.mark.parametrize("problem", ["digest", "cut", "exit", "format", "missing"])
def test_failed_install_keeps_active_version(web, problem):
    clis.install("filen", offer(web, "1.0.0"))
    content = {"exit": b"#!/bin/sh\nexit 1\n", "format": b"kein Programm"}.get(problem, GOOD)
    release = offer(web, "2.0.0", content, digest="0" * 64 if problem == "digest" else None)
    if problem == "cut":
        web.cut = 5
    if problem == "missing":
        web.pages.clear()
    with pytest.raises(CloudError):
        clis.install("filen", release)
    assert clis.state("filen")["version"] == "1.0.0"
    assert subprocess.run([clis.binary("filen")]).returncode == 0
    assert sorted(p.name for p in folder().iterdir()) == ["1.0.0", "aktiv"]


def test_noexec_is_explained(web, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(clis.subprocess, "run", refuse)
    with pytest.raises(CloudError, match="noexec"):
        clis.install("filen", offer(web, "1.0.0"))


def test_rollback_and_only_two_versions_stay(web):
    with pytest.raises(CloudError, match="keine vorige"):
        clis.rollback("filen")
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        clis.install("filen", offer(web, version))
    assert sorted(p.name for p in folder().iterdir()) == ["2.0.0", "3.0.0", "aktiv"]
    assert clis.state("filen")["previous"] == "2.0.0"
    clis.rollback("filen")
    assert (clis.state("filen")["version"], clis.state("filen")["previous"]) == ("2.0.0", "3.0.0")
    clis.install("filen", offer(web, "2.0.0"))  # dieselbe noch einmal, etwa nach einem Schaden
    assert (clis.state("filen")["version"], clis.state("filen")["previous"]) == ("2.0.0", "3.0.0")


@pytest.mark.parametrize("version", ["../../x", "aktiv", "", "1", "1.0.0/x", "1.0.0\n"])
def test_foreign_version_text_never_becomes_a_path(web, version):
    with pytest.raises(CloudError, match="Version"):
        clis.install("filen", Release(version, f"{web.url}/x", "sha256", "0" * 64))
    assert not folder().exists() or not any(folder().iterdir())


def test_download_stays_on_https(web, monkeypatch):
    release = offer(web, "1.0.0")
    monkeypatch.setattr(clis, "SCHEMES", ("https",))
    with pytest.raises(CloudError, match="https"):
        clis.install("filen", release)
    monkeypatch.setattr(clis, "SCHEMES", ("http",))  # jetzt führt eine Weiterleitung aus dem Erlaubten heraus
    web.pages["/1.0.0"] = "ftp://127.0.0.1/x"
    with pytest.raises(CloudError):
        clis.install("filen", release)


def test_too_large_download_is_stopped(web, monkeypatch):
    monkeypatch.setattr(clis, "MAX_BYTES", 10)
    with pytest.raises(CloudError, match="groß"):
        clis.install("filen", offer(web, "1.0.0"))


def test_environment_beats_managed_beats_system(web, monkeypatch, tmp_path):
    with pytest.raises(CliMissing, match="Filen-CLI ist noch nicht geladen"):
        clis.binary("filen")
    assert clis.state("filen")["source"] == "none"
    system = tmp_path / "home" / ".filen-cli" / "bin" / "filen"
    system.parent.mkdir(parents=True)
    system.write_bytes(GOOD)
    system.chmod(0o755)
    assert clis.binary("filen") == str(system) and clis.state("filen")["source"] == "system"
    clis.install("filen", offer(web, "1.0.0"))
    assert clis.binary("filen").startswith(str(folder()))
    monkeypatch.setenv("FILEN_CLI", "/eigene/filen")
    assert clis.binary("filen") == "/eigene/filen"


def test_proton_is_found_in_local_bin_and_path(monkeypatch, tmp_path):
    local = tmp_path / "home" / ".local" / "bin" / "proton-drive"
    local.parent.mkdir(parents=True)
    local.write_bytes(GOOD)
    local.chmod(0o755)
    assert clis.binary("proton") == str(local)
    monkeypatch.setenv("PATH", str(local.parent))
    assert clis.binary("proton") == str(local)


def test_latest_reads_both_sources(web, monkeypatch):
    monkeypatch.setattr(clis.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(clis, "LATEST", {"proton": f"{web.url}/p", "filen": f"{web.url}/f"})
    file = lambda platform, name: {"Url": f"https://proton.me/{name}", "Sha512CheckSum": "a" * 128, "Platform": platform}
    web.pages["/p"] = json.dumps({"Releases": [
        {"CategoryName": "Beta", "Version": "2.0.0", "Files": [file("linux/x64", "beta")]},
        {"CategoryName": "Stable", "Version": "1.2.0", "Files": [file("linux/arm64", "arm"), file("linux/x64", "x64")]},
        {"CategoryName": "Stable", "Version": "1.10.0", "Files": [file("linux/x64", "neu")]}]}).encode()
    web.pages["/f"] = json.dumps({"tag_name": "v0.0.40", "assets": [
        {"name": "filen-cli-v0.0.40-linux-arm64", "browser_download_url": "https://github.com/arm", "digest": "sha256:" + "c" * 64},
        {"name": "filen-cli-v0.0.40-linux-x64", "browser_download_url": "https://github.com/x64", "digest": "sha256:" + "b" * 64}]}).encode()
    assert clis.latest("proton") == Release("1.10.0", "https://proton.me/neu", "sha512", "a" * 128)
    assert clis.latest("filen") == Release("0.0.40", "https://github.com/x64", "sha256", "b" * 64)
    web.pages["/f"] = b'{"tag_name": "v0.0.41", "assets": []}'
    web.pages["/p"] = b"<html>"
    for cloud in ("proton", "filen"):
        with pytest.raises(CloudError):
            clis.latest(cloud)


def test_tested_versions_are_pinned():
    for cloud, algorithm, length in (("proton", "sha512", 128), ("filen", "sha256", 64)):
        release = clis.tested(cloud)
        assert release.url.startswith("https://") and release.version in release.url
        assert (release.algorithm, len(release.digest)) == (algorithm, length)


def test_unknown_processor_is_refused(monkeypatch):
    monkeypatch.setattr(clis.platform, "machine", lambda: "mips")
    with pytest.raises(CloudError, match="mips"):
        clis.tested("filen")
