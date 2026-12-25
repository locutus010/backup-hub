import hashlib
import os
import unicodedata

import pytest

from backup_hub.cloud import CloudError
from backup_hub.proton import ProtonClient
from backup_hub.trees import scan_local, walk_remote

ROOT = "/my-files/S"


def sha1(text):
    return hashlib.sha1(text.encode()).hexdigest()


def raw(name, **extra):
    return {"uid": "u", "name": {"ok": True, "value": name}, "type": "folder"} | extra


def test_scan_local_lists_files_folders_and_unclear(tmp_path):
    (tmp_path / "sub" / "leer").mkdir(parents=True)
    (tmp_path / "sub" / "a.txt").write_text("hallo")
    (tmp_path / "link.txt").symlink_to(tmp_path / "sub" / "a.txt")
    (tmp_path / "linkordner").symlink_to(tmp_path / "sub")
    os.mkfifo(tmp_path / "fifo")
    for folder in (tmp_path, tmp_path / "sub"):
        (folder / ".backup-hub").mkdir()
        (folder / ".backup-hub" / "x").write_text("x")
    tree = scan_local(tmp_path)
    assert set(tree.files) == {"sub/a.txt"}
    assert (tree.files["sub/a.txt"].path, tree.files["sub/a.txt"].size) == ("sub/a.txt", 5)
    assert set(tree.folders) == {"sub", "sub/leer"}
    assert tree.unclear == {".backup-hub", "link.txt", "linkordner", "fifo", "sub/.backup-hub"}
    assert tree.is_unclear("linkordner/a.txt") and not tree.is_unclear("linkordner2")


def test_scan_local_reports_names_that_are_not_utf8(tmp_path):
    with open(os.fsencode(tmp_path) + b"/gr\xfc\xdfe.txt", "w") as fh:
        fh.write("x")
    tree = scan_local(tmp_path)
    assert tree.files == {} and "UTF-8" in tree.notes[0]


def test_scan_local_raises_on_unreadable_folder(tmp_path):
    (tmp_path / "zu").mkdir()
    (tmp_path / "zu").chmod(0)
    try:
        with pytest.raises(PermissionError):
            scan_local(tmp_path)
    finally:
        (tmp_path / "zu").chmod(0o755)


def test_walk_remote_lists_nested_tree(remote):
    remote.put(f"{ROOT}/a.txt", "hallo", mtime=1700000000.5)
    remote.put(f"{ROOT}/x/y/b.txt", "welt")
    remote.folder(f"{ROOT}/leer")
    tree = walk_remote(ProtonClient(), ROOT)
    a = tree.files["a.txt"]
    assert (a.path, a.size, a.sha1, a.mark, a.mtime) == ("a.txt", 5, sha1("hallo"), sha1("hallo"), 1700000000.5)
    assert set(tree.files) == {"a.txt", "x/y/b.txt"}
    assert set(tree.folders) == {"x", "x/y", "leer"}
    assert walk_remote(ProtonClient(), "/my-files/fehlt") is None


def test_walk_skips_dangerous_names(remote):
    remote.folder(ROOT)
    remote.patch(raw_nodes={ROOT: [raw(n) for n in ("..", ".", "", "a/b", "x\0y", ".backup-hub")]})
    tree = walk_remote(ProtonClient(), ROOT)
    assert tree.files == {} and tree.folders == {}
    assert len(tree.notes) == 5
    assert tree.is_unclear(".backup-hub/tmp")


def test_walk_marks_undecryptable_and_docs(remote):
    remote.folder(f"{ROOT}/sub")
    remote.patch(raw_nodes={f"{ROOT}/sub": [
        {"uid": "u", "name": {"ok": False, "error": {}}, "type": "file"},
        raw("Brief", type="file", mediaType="application/vnd.proton.doc", activeRevision={"uid": "r"}),
        raw("Tabelle", type="file", mediaType="application/vnd.proton.sheet", activeRevision={"uid": "r"}),
        raw("Album", type="album"),
        raw("halb", type="file")]})
    tree = walk_remote(ProtonClient(), ROOT)
    assert tree.no_delete == {"sub"}
    assert tree.unclear == {"sub/Brief", "sub/Tabelle", "sub/Album", "sub/halb"}
    assert tree.files == {}


def test_walk_uses_revision_without_checksum(remote):
    remote.put(f"{ROOT}/a.txt", "x")
    remote.patch(no_sha1=[f"{ROOT}/a.txt"])
    entry = walk_remote(ProtonClient(), ROOT).files["a.txt"]
    assert (entry.sha1, entry.mark) == ("", f"rev:{ROOT}/a.txt#1")


def test_names_match_across_unicode_forms(remote, tmp_path):
    nfd = unicodedata.normalize("NFD", "Ä/ö.txt")
    nas = tmp_path / "nas"
    (nas / nfd).parent.mkdir(parents=True)
    (nas / nfd).write_text("x")
    remote.put(f"{ROOT}/Ä/ö.txt", "x")
    local, cloud = scan_local(nas), walk_remote(ProtonClient(), ROOT)
    assert set(local.files) == set(cloud.files) == {"Ä/ö.txt"}
    assert local.files["Ä/ö.txt"].path == nfd
    assert local.place("Ä/neu.txt") == unicodedata.normalize("NFD", "Ä") + "/neu.txt"
    assert local.place("ganz/neu/ü.txt") == "ganz/neu/ü.txt"


def test_two_names_with_the_same_key_are_unclear(remote):
    remote.put(f"{ROOT}/ä.txt", "1")
    remote.put(f"{ROOT}/" + unicodedata.normalize("NFD", "ä.txt"), "2")
    tree = walk_remote(ProtonClient(), ROOT)
    assert tree.files == {} and tree.unclear == {"ä.txt"}


def test_walk_error_is_raised(remote):
    remote.put(f"{ROOT}/x/y/b.txt", "welt")
    remote.patch(broken=[f"{ROOT}/x/y"])
    with pytest.raises(CloudError):
        walk_remote(ProtonClient(), ROOT)
