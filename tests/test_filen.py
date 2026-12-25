import logging
import os
import signal
import subprocess
import sys
import threading
import time
import unicodedata

import pytest

from backup_hub import filen
from backup_hub.cloud import AuthError, Cancelled, CloudError, NotFoundError
from backup_hub.filen import FilenClient
from tests.conftest import FILEN_ACCOUNT

HARD_NAMES = ["Übergröße ß.txt", "a#b?c%20d.txt", 'x: "1" <2>|3\\4 &amp;.txt', "[a] {b}*.txt", "-führend", " Rand ",
              "'einfach'", "emoji 🎄.txt", unicodedata.normalize("NFD", "zerlegt ü.txt"), "+plus&und=.txt", "~;,@!$().txt"]


@pytest.fixture
def client(filen_cloud):
    with FilenClient() as c:
        yield c


def write(folder, name, text, mtime=1700000000.5):
    path = folder / name
    path.write_text(text)
    os.utime(path, (mtime, mtime))
    return path


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_nodes_describe_files_and_folders(filen_cloud, client):
    filen_cloud.put("/a/x.txt", "hallo", mtime=1700000000)
    filen_cloud.folder("/a/sub")
    found = {n.name: n for n in client.nodes("/a")}
    x = found["x.txt"]
    assert (x.kind, x.size, x.mtime, x.sha1, x.mark) == ("file", 5, 1700000000.0, "", f"rev:{x.uid}")
    assert x.uid == filen_cloud.uids["/a/x.txt"] and found["sub"].kind == "folder"
    assert [n.name for n in client.nodes("/")] == ["a"] == [n.name for n in client.nodes("")]
    with pytest.raises(NotFoundError):
        client.nodes("/fehlt")
    with pytest.raises(NotFoundError):
        client.nodes("/a/x.txt")


def test_undecryptable_names_have_none(filen_cloud, client):
    filen_cloud.put("/a/x.txt", "hallo")
    filen_cloud.patch(undecryptable=["/a/x.txt"])
    [node] = client.nodes("/a")
    assert node.name is None


def test_round_trip_keeps_content_name_and_time(filen_cloud, client, tmp_path):
    source, target = tmp_path / "quelle", tmp_path / "ziel"
    source.mkdir()
    target.mkdir()
    paths = [write(source, name, f"Inhalt {name}") for name in HARD_NAMES]
    assert client.upload_many(paths, "/Tiefer Ordner/ä#1") == {}
    assert {p: v[-1] for p, v in filen_cloud.files.items()} == {
        f"/Tiefer Ordner/ä#1/{name}": f"Inhalt {name}" for name in HARD_NAMES}
    assert set(filen_cloud.mtimes.values()) == {1700000000.5}
    nodes = client.nodes("/Tiefer Ordner/ä#1")
    assert sorted(n.name for n in nodes) == sorted(HARD_NAMES)
    client.download_many([f"/Tiefer Ordner/ä#1/{n.name}" for n in nodes], target)
    assert {p.name: p.read_text() for p in target.iterdir()} == {name: f"Inhalt {name}" for name in HARD_NAMES}


def test_empty_file_survives_restart(filen_cloud, tmp_path):
    """PUT meldet bei leeren Dateien Erfolg, ohne sie hochzuladen."""
    with FilenClient() as c:
        path = write(tmp_path, "leer.txt", "")
        c.upload(path, "/x")
        mark = c.uploaded_mark("/x/leer.txt", 0, "egal")
    with FilenClient() as c:
        [node] = c.nodes("/x")
        assert (node.name, node.size, node.mark) == ("leer.txt", 0, mark)
        (tmp_path / "ziel").mkdir()
        c.download_many(["/x/leer.txt"], tmp_path / "ziel")
    assert (tmp_path / "ziel" / "leer.txt").read_bytes() == b""


def test_new_mark_after_upload_same_mark_after_move(filen_cloud, client, tmp_path):
    path = write(tmp_path, "a.txt", "eins")
    client.upload(path, "/x")
    first = client.uploaded_mark("/x/a.txt", 4, "")
    write(tmp_path, "a.txt", "zwei!")
    client.upload(path, "/x")
    second = client.uploaded_mark("/x/a.txt", 5, "")
    assert first != second and filen_cloud.files["/x/a.txt"] == ["eins", "zwei!"]
    client.ensure_folder("/y")
    client.move("/x/a.txt", "/y")
    assert [n.mark for n in client.nodes("/y")] == [second]


def test_mark_belongs_to_the_own_upload(filen_cloud, client, tmp_path):
    """Ändert ein anderes Gerät die Datei gleich danach, darf dessen Fassung nicht als die eigene gelten."""
    client.upload(write(tmp_path, "a.txt", "eigen"), "/x")
    own = filen_cloud.uids["/x/a.txt"]
    filen_cloud.put("/x/a.txt", "fremd")
    assert client.uploaded_mark("/x/a.txt", 5, "") == f"rev:{own}"


def test_wrong_size_after_upload_is_an_error(filen_cloud, client, tmp_path):
    filen_cloud.patch(wrong_size=["/x/a.txt"])
    failed = client.upload_many([write(tmp_path, "a.txt", "12345678"), write(tmp_path, "b.txt", "gut")], "/x")
    assert list(failed) == ["a.txt"] and "Größe" in failed["a.txt"]


def test_shrinking_file_is_a_failure(filen_cloud, client, tmp_path, monkeypatch):
    path = write(tmp_path, "a.txt", "x" * 1000)
    real = filen._size
    monkeypatch.setattr(filen, "_size", lambda fh: real(fh) + 500)
    failed = client.upload_many([path], "/x")
    assert "a.txt" in failed and filen_cloud.files == {}
    monkeypatch.setattr(filen, "_size", lambda fh: 400)  # eine wachsende Datei: nur der Stand von eben
    assert client.upload_many([path], "/x") == {} and len(filen_cloud.files["/x/a.txt"][-1]) == 400


def test_failed_date_does_not_undo_the_upload(filen_cloud, client, tmp_path, caplog):
    filen_cloud.patch(fail={"PROPPATCH": 9})
    client.upload(write(tmp_path, "a.txt", "x"), "/x")
    assert "/x/a.txt" in filen_cloud.files and "Änderungsdatum" in caplog.text


def test_missing_local_file_fails_alone(filen_cloud, client, tmp_path):
    failed = client.upload_many([tmp_path / "weg.txt", write(tmp_path, "da.txt", "x")], "/x")
    assert list(failed) == ["weg.txt"] and "/x/da.txt" in filen_cloud.files


def test_short_download_is_a_failure(filen_cloud, client, tmp_path):
    filen_cloud.put("/x/a.txt", "12345678")
    filen_cloud.patch(cut=["/x/a.txt"])
    with pytest.raises(CloudError, match="unvollständig"):
        client.download_many(["/x/a.txt"], tmp_path)
    with pytest.raises(NotFoundError):
        client.download_many(["/x/fehlt"], tmp_path)


def test_archive_moves_and_reports_what_did_not_arrive(filen_cloud, client):
    for name in "abcd":
        filen_cloud.put(f"/x/{name}", name)
    filen_cloud.put("/archiv/d", "belegt")
    filen_cloud.patch(refuse=["/x/b"], lost_moves=["/x/c"])
    uids = {filen_cloud.uids[f"/x/{n}"]: f"/x/{n}" for n in "abcd"}
    failed = client.archive_many(uids, "/archiv")
    assert sorted(uids[u] for u in failed) == ["/x/b", "/x/c", "/x/d"]
    assert filen_cloud.files["/archiv/a"] == ["a"] and filen_cloud.files["/archiv/d"] == ["belegt"]
    assert {"/x/b", "/x/c", "/x/d"} <= filen_cloud.files.keys()


@pytest.mark.parametrize("broken", [1, 99])
def test_archive_knows_what_moved_when_the_check_fails(filen_cloud, client, monkeypatch, broken):
    """Fällt das Netz gleich nach dem Verschieben aus, müssen die alten Fassungen trotzdem in die Versionsliste."""
    monkeypatch.setattr(filen, "CHECK_SLEEP", 0)
    for name in "abc":
        filen_cloud.put(f"/x/{name}", name)
    filen_cloud.patch(refuse=["/x/b"])
    client.ensure_folder("/archiv")
    uids, original, left = filen_cloud.uids, client._list, [broken]

    def listing(real):
        if real == "/archiv" and left[0]:
            left[0] -= 1
            raise CloudError("Netz weg")
        return original(real)

    monkeypatch.setattr(client, "_list", listing)
    assert list(client.archive_many({uids[f"/x/{n}"]: f"/x/{n}" for n in "abc"}, "/archiv")) == [uids["/x/b"]]


def test_move_never_replaces(filen_cloud, client):
    filen_cloud.put("/x/a", "neu")
    filen_cloud.put("/y/a", "alt")
    with pytest.raises(CloudError):
        client.move("/x/a", "/y")
    assert filen_cloud.files == {"/x/a": ["neu"], "/y/a": ["alt"]}


def test_trash(filen_cloud, client):
    for name in "abc":
        filen_cloud.put(f"/x/{name}", name)
    filen_cloud.patch(refuse=["/x/b"])
    uid = filen_cloud.uids
    items = {uid["/x/a"]: "/x/a", uid["/x/b"]: "/x/b", "fort": "/x/weg", "fort2": "/kein/ordner/a", "alt": "/x/c"}
    failed = client.trash_many(items)
    assert set(failed) == {uid["/x/b"], "alt"} and "geändert" in failed["alt"]
    assert set(filen_cloud.files) == {"/x/b", "/x/c"} and filen_cloud.trashed["/x/a"] == ["a"]
    filen_cloud.patch(refuse=[])
    client.trash("/x")
    assert filen_cloud.folders == [""]


def test_folder_with_other_case_is_the_same_folder(filen_cloud, client, tmp_path):
    filen_cloud.put("/Fotos/Urlaub/a.txt", "x")
    client.ensure_folder("/fotos/URLAUB/neu")
    assert filen_cloud.folders == ["", "/Fotos", "/Fotos/Urlaub", "/Fotos/Urlaub/neu"]
    assert [n.name for n in client.nodes("/FOTOS/urlaub") if n.kind == "file"] == ["a.txt"]
    assert client.exists("/fotos/urlaub") and client.exists("/fotos/urlaub/A.TXT") and not client.exists("/fotos/b")
    client.upload(write(tmp_path, "b.txt", "y"), "/fotos/urlaub")
    assert "/Fotos/Urlaub/b.txt" in filen_cloud.files
    client.download_many(["/fotos/urlaub/a.txt"], tmp_path)
    assert (tmp_path / "a.txt").read_text() == "x"


def test_known_folder_that_vanished_is_noticed(filen_cloud, client):
    filen_cloud.put("/a/b/x.txt", "x")
    client.nodes("/a/b")
    filen_cloud.drop("/a")
    assert not client.exists("/a/b/x.txt") and not client.exists("/a")


def test_ensure_folder_over_a_file_is_an_error(filen_cloud, client):
    filen_cloud.put("/x/a", "Datei")
    with pytest.raises(CloudError):
        client.ensure_folder("/x/a/b")


def test_session(filen_cloud, tmp_path):
    with FilenClient() as c:
        assert c.check_session() is True
    filen_cloud.patch(expired=True)
    with FilenClient() as c:
        assert c.check_session() is False
        with pytest.raises(AuthError):
            c.nodes("/")


def test_without_login_nothing_is_started(filen_cloud, tmp_path, monkeypatch):
    (tmp_path / "filen" / ".filen-cli-auth-config").unlink()
    monkeypatch.setattr(filen.subprocess, "Popen", lambda *a, **k: pytest.fail("gestartet"))
    with FilenClient() as c:
        assert c.check_session() is False


def test_offline_is_not_logged_out(filen_cloud):
    filen_cloud.patch(offline=True)
    with FilenClient() as c, pytest.raises(CloudError) as caught:
        c.check_session()
    assert not isinstance(caught.value, AuthError)
    filen_cloud.patch(offline=False)
    with FilenClient() as c:
        c.nodes("/")
        filen_cloud.patch(offline=True)  # Netz fällt mitten im Lauf aus
        with pytest.raises(CloudError):
            c.check_session()


def test_server_ends_with_the_client(filen_cloud):
    with pytest.raises(ZeroDivisionError):
        with FilenClient() as c:
            c.nodes("/")
            pid = c._server.pid
            assert alive(pid)
            1 / 0
    assert not alive(pid)
    FilenClient().close()  # nie gestartet


def test_server_ends_quickly_even_if_interrupts_are_ignored(filen_cloud):
    """So erben es Unterprozesse, wenn eine Shell das Programm im Hintergrund startet."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        started = time.monotonic()
        with FilenClient() as c:
            c.nodes("/")
        assert time.monotonic() - started < 5
    finally:
        signal.signal(signal.SIGINT, before)


def test_no_server_outlives_the_program(filen_cloud):
    """Die Verbindung wird im Hintergrund geprüft. Endet das Programm mittendrin, räumt dort niemand mehr auf."""
    script = """
import threading, time
from backup_hub.filen import FilenClient
client, ready = FilenClient(), threading.Event()
def check():
    client.nodes("/")
    print(client._server.pid, flush=True)
    ready.set()
    time.sleep(60)
threading.Thread(target=check, daemon=True).start()
ready.wait(20)
"""
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    pid, end = int(done.stdout), time.monotonic() + 5
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.02)
    assert not alive(pid)


def test_dead_server_is_started_again(filen_cloud, client):
    filen_cloud.put("/a/x", "1")
    client.nodes("/a")
    client._server.kill()
    client._server.wait()
    assert [n.name for n in client.nodes("/a")] == ["x"]


def test_parallel_first_use_starts_one_server(filen_cloud, client, monkeypatch):
    started, original = [], filen.subprocess.Popen
    monkeypatch.setattr(filen.subprocess, "Popen", lambda *a, **k: started.append(1) or original(*a, **k))
    threads = [threading.Thread(target=client.nodes, args=("/",)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert started == [1]


def test_listing_can_be_cancelled(filen_cloud):
    cancel = threading.Event()
    cancel.set()
    with FilenClient(cancel) as c, pytest.raises(Cancelled):
        c.nodes("/")


def test_password_and_output_stay_out_of_errors(filen_cloud, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    said = []
    with FilenClient() as c:
        c.nodes("/")
        password = c._password
        filen_cloud.patch(fail={"PUT": 9, "PROPFIND": 0})
        said += c.upload_many([write(tmp_path, "a", "x")], "/x").values()
    for state in ({"offline": True}, {"offline": False, "expired": True}):
        filen_cloud.patch(**state)
        with FilenClient() as c:
            try:
                c.nodes("/")
            except CloudError as exc:
                said.append(str(exc))
    assert len(said) == 3
    text = caplog.text + " ".join(said)
    assert password not in text and FILEN_ACCOUNT["email"] not in text


def test_garbled_listing_is_an_error(filen_cloud, client, monkeypatch):
    client.nodes("/")
    for status, body in ((207, b"<D:multistatus"), (200, b""), (207, b"<x/>"), (500, b"")):
        monkeypatch.setattr(client, "_request", lambda *a, **k: (status, body))
        with pytest.raises(CloudError):
            client.nodes("/")
