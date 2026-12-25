"""Die Fake-CLI muss die Eigenheiten des Originals zeigen, sonst prüfen die übrigen Tests das Falsche."""
import base64
import http.client
import os
import socket
import subprocess
import time
from urllib.parse import quote

import pytest

from tests.conftest import FAKE_FILEN


@pytest.fixture
def dav(filen_cloud, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([FAKE_FILEN, "--skip-update", "webdav", "--w-user", "u", "--w-password", "p",
                                "--w-hostname", "127.0.0.1", "--w-port", str(port)], stdout=subprocess.DEVNULL)

    def call(method, path, body=b"", auth="u:p", **headers):
        for _ in range(200):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.connect()
                break
            except ConnectionRefusedError:
                time.sleep(0.02)
        c.request(method, quote(path), body, {"Authorization": "Basic " + base64.b64encode(auth.encode()).decode(),
                                              "Content-Length": str(len(body))} | headers)
        answer = c.getresponse()
        return answer.status, answer.read().decode()

    call.port = port
    yield call
    process.kill()
    process.wait()


def test_wrong_password_is_refused(dav):
    assert dav("PROPFIND", "/", auth="u:x")[0] == 401


def test_put_without_content_only_pretends(dav, filen_cloud):
    assert dav("PUT", "/a/leer")[0] == 201 and filen_cloud.files == {}


def test_put_sets_the_current_time_and_a_new_uid(dav, filen_cloud):
    dav("PUT", "/a/x", b"1")
    first = filen_cloud.uids["/a/x"]
    assert abs(filen_cloud.mtimes["/a/x"] - time.time()) < 60
    dav("PUT", "/a/x", b"2")
    assert filen_cloud.uids["/a/x"] != first and filen_cloud.files["/a/x"] == ["1", "2"]


def test_names_with_other_case_replace_each_other(dav, filen_cloud):
    dav("PUT", "/a/Foto.jpg", b"1")
    dav("PUT", "/a/foto.jpg", b"2")
    assert filen_cloud.files == {"/a/foto.jpg": ["1", "2"]}
    assert dav("PROPFIND", "/A", Depth="1")[0] == 404  # die Suche unterscheidet dagegen


def test_move_needs_a_free_target_and_the_right_host(dav, filen_cloud):
    filen_cloud.put("/a/x", "1")
    filen_cloud.put("/b/x", "2")
    host = f"http://127.0.0.1:{dav.port}"
    assert dav("MOVE", "/a/x", Destination=f"{host}/b/x")[0] == 403
    assert dav("MOVE", "/a/x", Destination="http://woanders/b/y")[0] == 400
    uid = filen_cloud.uids["/a/x"]
    assert dav("MOVE", "/a/x", Destination=f"{host}/c/x")[0] == 201
    assert filen_cloud.uids["/c/x"] == uid and filen_cloud.files["/b/x"] == ["2"]


def test_single_lookup_is_cached_but_lists_are_fresh(dav, filen_cloud):
    dav("PUT", "/a/x", b"1")
    own = filen_cloud.uids["/a/x"]
    filen_cloud.put("/a/x", "fremd")
    assert own in dav("PROPFIND", "/a/x", Depth="0")[1]
    assert own not in dav("PROPFIND", "/a", Depth="1")[1]


def test_without_login_it_waits_forever(filen_cloud, tmp_path):
    (tmp_path / "filen" / ".filen-cli-auth-config").unlink()
    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run([FAKE_FILEN, "--skip-update", "webdav", "--w-port", "1"], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=0.5, cwd=tmp_path)


def test_update_prompt_without_the_switch(filen_cloud):
    assert subprocess.run([FAKE_FILEN, "webdav"], capture_output=True).returncode != 0
