import json
import subprocess

import pytest

from backup_hub import proton
from backup_hub.cloud import AuthError, CloudError, NotFoundError, UnsupportedNameError
from backup_hub.proton import ProtonClient


def test_ensure_folder_creates_all_levels_once(remote):
    client = ProtonClient()
    client.ensure_folder("/my-files/backup/nas/docs")
    client.ensure_folder("/my-files/backup/nas/docs")
    assert remote.folders == ["/my-files", "/my-files/backup", "/my-files/backup/nas",
                              "/my-files/backup/nas/docs"]


def test_upload_requires_folder_and_keeps_old_version(remote, tmp_path):
    local = tmp_path / "a.txt"
    local.write_text("alt")
    client = ProtonClient()
    with pytest.raises(NotFoundError):
        client.upload(local, "/my-files/fehlt")
    client.upload(local, "/my-files")
    local.write_text("neu")
    client.upload(local, "/my-files")
    assert remote.files == {"/my-files/a.txt": ["alt", "neu"]}


@pytest.mark.parametrize("name", ["[a] b.txt", "st*rn.txt", "fr?ge.txt", "{x}.txt", "zu].txt", "zu\\rück.txt"])
def test_upload_takes_pattern_characters_literally(remote, tmp_path, name):
    folder = tmp_path / "ordner [2024]" if name == "[a] b.txt" else tmp_path
    folder.mkdir(exist_ok=True)
    (folder / name).write_text("richtig")
    for decoy in ("a b.txt", "stern.txt", "frage.txt"):
        (folder / decoy).write_text("falsch")
    ProtonClient().upload(folder / name, "/my-files")
    assert remote.files == {f"/my-files/{name}": ["richtig"]}


@pytest.mark.parametrize("name", ["{x,y}.txt", "{1..3}.txt", "[a]\\b.txt"])
def test_upload_rejects_names_the_cli_cannot_take(remote, tmp_path, name):
    with pytest.raises(UnsupportedNameError, match="umbenennen"):
        ProtonClient().upload(tmp_path / name, "/my-files")


def test_move_download_and_trash(remote, tmp_path):
    remote.patch(folders=["/my-files", "/my-files/x"], files={"/my-files/a.txt": ["hallo"]})
    client = ProtonClient()
    client.move("/my-files/a.txt", "/my-files/x")
    client.download_many(["/my-files/x/a.txt"], tmp_path)
    assert (tmp_path / "a.txt").read_text() == "hallo"
    client.trash("/my-files/x")
    assert remote.files == {}


def test_move_detects_failure_despite_exit_code_zero(remote):
    files = {"/my-files/a.txt": ["neu"], "/my-files/x/a.txt": ["alt"]}
    remote.patch(folders=["/my-files", "/my-files/x"], files=files)
    with pytest.raises(CloudError, match="NodeWithSameNameExists"):
        ProtonClient().move("/my-files/a.txt", "/my-files/x")
    assert remote.files == files


@pytest.mark.parametrize("output", ["", "[]", "{}", '[{"uid": "x"}]'])
def test_move_and_trash_never_assume_success(monkeypatch, output):
    client = ProtonClient()
    monkeypatch.setattr(client, "_run", lambda *a, **k: output)
    with pytest.raises(CloudError):
        client.move("/my-files/a", "/my-files/b")
    with pytest.raises(CloudError):
        client.trash("/my-files/a")


def test_upload_error_names_the_reason(remote, tmp_path):
    (tmp_path / "x").write_text("Datei heißt wie ein Cloud-Ordner")
    remote.patch(folders=["/my-files", "/my-files/x"])
    with pytest.raises(CloudError, match="only upload a new version to a file"):
        ProtonClient().upload(tmp_path / "x", "/my-files")


def test_upload_many_reports_failures_by_name(remote, tmp_path):
    remote.patch(folders=["/my-files", "/my-files/x"])
    paths = [tmp_path / name for name in ("a", "x", "[b]")]
    for path in paths:
        path.write_text(path.name)
    failed = ProtonClient().upload_many(paths, "/my-files")
    assert list(failed) == ["x"] and "only upload a new version" in failed["x"]
    assert remote.files == {"/my-files/a": ["a"], "/my-files/[b]": ["[b]"]}


def test_file_without_possible_thumbnail_is_uploaded_without_one(remote, tmp_path):
    remote.patch(no_thumbnail=["b.tif", "[c].tif"], calls=[])
    paths = [tmp_path / name for name in ("a.jpg", "b.tif", "[c].tif")]
    for path in paths:
        path.write_text(path.name)
    assert ProtonClient().upload_many(paths, "/my-files") == {}
    assert remote.files == {f"/my-files/{path.name}": [path.name] for path in paths}
    assert json.loads(remote.path.read_text())["calls"] == [["filesystem", "upload"]] * 2


def test_missing_thumbnail_does_not_hide_other_failures(remote, tmp_path):
    remote.patch(no_thumbnail=["b.tif"], folders=["/my-files", "/my-files/x"])
    paths = [tmp_path / name for name in ("a", "b.tif", "x")]
    for path in paths:
        path.write_text(path.name)
    failed = ProtonClient().upload_many(paths, "/my-files")
    assert list(failed) == ["x"] and "only upload a new version" in failed["x"]
    assert remote.files == {"/my-files/a": ["a"], "/my-files/b.tif": ["b.tif"]}


def test_failed_second_try_keeps_what_was_already_uploaded(monkeypatch, tmp_path):
    first = json.dumps({"transferredItems": 1, "skippedItems": 0, "failedItems": 1,
                        "failures": [{"name": "b.tif", "error": "Failed to generate thumbnails (use --skip-thumbnails …)"}]})
    answers = [subprocess.CompletedProcess([], 1, first, ""), subprocess.CompletedProcess([], 1, "", "fetch failed")]
    monkeypatch.setattr(proton.subprocess, "run", lambda *a, **k: answers.pop(0))
    assert ProtonClient().upload_many([tmp_path / "a", tmp_path / "b.tif"], "/my-files") == {"b.tif": "fetch failed"}


@pytest.mark.parametrize("code, report", [
    (0, ""),
    (0, '{"transferredItems": 1, "skippedItems": 0, "failedItems": 0, "failures": []}'),
    (1, '{"transferredItems": 2, "skippedItems": 0, "failedItems": 0, "failures": []}'),
    (1, '{"transferredItems": 1, "skippedItems": 0, "failedItems": 1, "failures": [{"name": "fremd", "error": "x"}]}'),
])
def test_upload_many_distrusts_reports_that_do_not_add_up(monkeypatch, tmp_path, code, report):
    done = subprocess.CompletedProcess([], code, report, "")
    monkeypatch.setattr(proton.subprocess, "run", lambda *a, **k: done)
    with pytest.raises(CloudError):
        ProtonClient().upload_many([tmp_path / "a", tmp_path / "b"], "/my-files")


def test_download_many(remote, tmp_path):
    for name in ("a", "[b]", "c"):
        remote.put(f"/my-files/{name}", name)
    ProtonClient().download_many(["/my-files/a", "/my-files/[b]"], tmp_path)
    assert (tmp_path / "a").read_text() == "a" and (tmp_path / "[b]").read_text() == "[b]"
    with pytest.raises(NotFoundError):
        ProtonClient().download_many(["/my-files/a", "/my-files/fehlt"], tmp_path)


def test_trash_many_reports_each_item(remote, monkeypatch):
    monkeypatch.setattr(proton, "NODE_BATCH", 2)
    for name in "abcde":
        remote.put(f"/my-files/{name}", name)
    remote.patch(refuse=["/my-files/b"])
    items = {f"uid:/my-files/{n}": f"/my-files/{n}" for n in "abcd"} | {"uid:weg": "/my-files/weg"}
    failed = ProtonClient().trash_many(items)
    assert list(failed) == ["uid:/my-files/b"] and "Refused" in failed["uid:/my-files/b"]
    assert set(remote.files) == {"/my-files/b", "/my-files/e"}


def test_trash_many_needs_a_confirmation_for_every_item(monkeypatch):
    client = ProtonClient()
    monkeypatch.setattr(client, "_run", lambda *a, **k: '[{"uid": "1", "ok": true}, {"uid": "fremd", "ok": true}]')
    assert list(client.trash_many({"1": "/my-files/a", "2": "/my-files/b"})) == ["2"]


def test_missing_session(remote):
    remote.patch(logged_in=False)
    assert ProtonClient().check_session() is False
    with pytest.raises(AuthError):
        ProtonClient().nodes("/my-files")


def test_missing_binary_and_timeout_become_proton_errors(remote, monkeypatch):
    with pytest.raises(CloudError, match="nicht ausführbar"):
        ProtonClient("/nicht/da").nodes("/my-files")

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("proton-drive", 1)

    monkeypatch.setattr(proton.subprocess, "run", hang)
    with pytest.raises(CloudError, match="Zeitüberschreitung"):
        ProtonClient().nodes("/my-files")


def test_download_many_restores_names_the_cli_changes(remote, tmp_path):
    names = ["a*.txt", "a?.txt", "a_.txt", 'x: "1" <2>|3\\4', "normal ü.txt"]
    for name in names:
        remote.put(f"/my-files/{name}", f"Inhalt von {name}")
    target = tmp_path / "ziel"
    target.mkdir()
    ProtonClient().download_many([f"/my-files/{name}" for name in names], target)
    assert {p.name: p.read_text() for p in target.iterdir()} == {n: f"Inhalt von {n}" for n in names}


def test_listing_survives_a_briefly_locked_cli_database(remote, monkeypatch):
    monkeypatch.setattr(proton, "BUSY_SLEEP", 0.0)
    remote.put("/my-files/a", "1")
    remote.patch(busy={"list": 2})
    assert [n.name for n in ProtonClient().nodes("/my-files")] == ["a"]
    remote.patch(busy={"list": 99})
    with pytest.raises(CloudError, match="SQLITE_BUSY"):
        ProtonClient().nodes("/my-files")


def copy_items(*names):
    return {f"uid:/my-files/{n}": f"/my-files/{n}" for n in names}


def test_archive_many_keeps_source_and_reports_taken_names(remote):
    remote.put("/my-files/a", "alt")
    remote.put("/my-files/a", "neu")
    remote.put("/my-files/b", "b")
    remote.put("/my-files/ziel/b", "belegt")
    failed = ProtonClient().archive_many(copy_items("a", "b"), "/my-files/ziel")
    assert list(failed) == ["uid:/my-files/b"] and "SameName" in failed["uid:/my-files/b"]
    assert remote.files["/my-files/ziel/a"] == ["neu"] and remote.files["/my-files/a"] == ["alt", "neu"]
    assert remote.files["/my-files/ziel/b"] == ["belegt"]


def test_archive_many_splits_into_batches(remote, monkeypatch):
    monkeypatch.setattr(proton, "NODE_BATCH", 2)
    for name in "abcde":
        remote.put(f"/my-files/{name}", name)
    remote.folder("/my-files/ziel")
    client, calls = ProtonClient(), []
    original = client._json
    client._json = lambda *args: calls.append(args) or original(*args)
    assert client.archive_many(copy_items(*"abcde"), "/my-files/ziel") == {}
    assert len(calls) == 3 and "/my-files/ziel/e" in remote.files


def test_archive_many_missing_source_fails_only_that_one(remote):
    remote.put("/my-files/a", "a")
    remote.folder("/my-files/ziel")
    failed = ProtonClient().archive_many(copy_items("a", "fehlt"), "/my-files/ziel")
    assert failed == {"uid:/my-files/fehlt": "in der Cloud nicht gefunden"}
    assert "/my-files/ziel/a" in remote.files


def test_folder_created_by_someone_else_meanwhile_is_fine(remote, monkeypatch):
    """Backup und Sync legen beim ersten Mal womöglich gleichzeitig denselben Oberordner an."""
    client = ProtonClient()
    remote.folder("/my-files/a")
    original, answers = client.exists, iter([False, True])  # erst fehlt der Ordner noch, dann war der andere schneller
    monkeypatch.setattr(client, "exists", lambda path: next(answers) if path == "/my-files/a" else original(path))
    client.ensure_folder("/my-files/a/b")
    assert "/my-files/a/b" in remote.folders


def test_folder_that_cannot_be_created_is_an_error(remote):
    remote.patch(fail={"create-folder": 1})
    with pytest.raises(CloudError):
        ProtonClient().ensure_folder("/my-files/a")
