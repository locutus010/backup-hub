import subprocess

import pytest

from protonback import proton
from protonback.proton import AuthError, NotFoundError, ProtonClient, ProtonError, UnsupportedNameError


def test_list_maps_real_json_schema(remote):
    remote.patch(folders=["/my-files", "/my-files/docs"], files={"/my-files/a.txt": ["hallo"]})
    entries = {e.name: e for e in ProtonClient().list("/my-files")}
    assert entries["a.txt"].path == "/my-files/a.txt"
    assert (entries["a.txt"].is_dir, entries["a.txt"].size) == (False, 5)
    assert entries["docs"].is_dir is True


def test_list_skips_undecryptable_names_and_escapes_slash(monkeypatch):
    client = ProtonClient()
    monkeypatch.setattr(client, "_run", lambda *a, **k:
                        '[{"name": {"ok": false}, "type": "file"},'
                        ' {"name": {"ok": true, "value": "a/b"}, "type": "folder"}]')
    assert [e.path for e in client.list("/my-files")] == ["/my-files/a\\/b"]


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


def test_move_download_trash_and_size(remote, tmp_path):
    remote.patch(folders=["/my-files", "/my-files/x"], files={"/my-files/a.txt": ["hallo"]})
    client = ProtonClient()
    client.move("/my-files/a.txt", "/my-files/x")
    client.download("/my-files/x/a.txt", tmp_path)
    assert (tmp_path / "a.txt").read_text() == "hallo"
    assert client.folder_size("/my-files/x") == 5
    client.trash("/my-files/x")
    assert remote.files == {}


def test_missing_session(remote):
    remote.patch(logged_in=False)
    assert ProtonClient().check_session() is False
    with pytest.raises(AuthError):
        ProtonClient().list("/my-files")


def test_missing_binary_and_timeout_become_proton_errors(remote, monkeypatch):
    with pytest.raises(ProtonError, match="nicht ausführbar"):
        ProtonClient("/nicht/da").list("/my-files")

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("proton-drive", 1)

    monkeypatch.setattr(proton.subprocess, "run", hang)
    with pytest.raises(ProtonError, match="Zeitüberschreitung"):
        ProtonClient().list("/my-files")


def test_default_binary_finds_local_bin_without_path(monkeypatch, tmp_path):
    monkeypatch.delenv("PROTON_DRIVE_CLI")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert proton.default_binary() == str(tmp_path / ".local/bin/proton-drive")
