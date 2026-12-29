import hashlib
import re
import threading
from pathlib import Path

import pytest

import backup_hub
from backup_hub.cloud import Cancelled
from backup_hub.proton import ProtonClient


def test_proton_nodes_are_neutral(remote):
    remote.put("/my-files/a.txt", "abc", mtime=1767225600.0)
    remote.folder("/my-files/docs")
    file, docs = ProtonClient().nodes("/my-files")
    assert (docs.name, docs.kind) == ("docs", "folder")
    assert (file.name, file.kind, file.size, file.mtime) == ("a.txt", "file", 3, 1767225600.0)
    assert file.sha1 == file.mark == hashlib.sha1(b"abc").hexdigest() and file.uid == "uid:/my-files/a.txt"


def test_proton_nodes_without_checksum_use_the_revision(remote):
    remote.put("/my-files/a.txt", "abc")
    remote.patch(no_sha1=["/my-files/a.txt"])
    [node] = ProtonClient().nodes("/my-files")
    assert (node.sha1, node.mark) == ("", "rev:/my-files/a.txt#1")


def test_proton_nodes_mark_unreadable_and_documents(remote):
    remote.patch(raw_nodes={"/my-files": [
        {"uid": "1", "name": {"ok": False, "error": {}}, "type": "folder"},
        {"uid": "2", "name": {"ok": True, "value": "Brief"}, "type": "file",
         "mediaType": "application/vnd.proton.doc", "activeRevision": {"uid": "r"}},
        {"uid": "3", "name": {"ok": True, "value": "halb"}, "type": "file"}]})
    found = ProtonClient().nodes("/my-files")
    assert [(n.name, n.kind) for n in found] == [(None, "folder"), ("Brief", "other"), ("halb", "other")]


def test_nodes_stop_when_cancelled(remote):
    cancel = threading.Event()
    client = ProtonClient(cancel=cancel)
    assert client.nodes("/my-files") == []
    cancel.set()
    with pytest.raises(Cancelled):
        client.nodes("/my-files")


@pytest.mark.parametrize("name", ["engine", "syncer", "trees", "browse", "reconcile", "runner", "photos"])
def test_core_does_not_know_providers(name):
    code = (Path(backup_hub.__file__).parent / f"{name}.py").read_text()
    assert not re.search(r"^\s*(from|import) .*\b(proton|filen)\b", code, re.M)
