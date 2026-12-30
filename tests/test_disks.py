"""Platten erkennen und einrichten, und was der Client auf ihnen tut."""
import errno
import json
import os
import shutil
import threading
import time

import pytest

from backup_hub import disks
from backup_hub.cloud import Cancelled, CloudError, NotFoundError, TargetMissing, TargetProblem
from backup_hub.disks import MARKER, DiskClient

NOW, OLD = "/backup-hub/aktuell/docs", "/backup-hub/alte-versionen/docs/2026-12-28_03-00-00"


@pytest.fixture
def disk(slot):
    slot()
    return disks.set_up("platte")


@pytest.fixture
def client(disk):
    with DiskClient(disk.id, disk.name) as client:
        yield client


def files(slot, name="platte"):
    base = slot.root / name / "backup-hub"
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*") if p.is_file()}


def make(folder, name, text, mtime=1_700_000_000.25):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (mtime, mtime))
    return path


# --- Erkennen und einrichten

def test_only_mounted_folders_are_disks(slot):
    slot("usb")
    (slot.root / "leer").mkdir()  # Einhängepunkt ohne Platte
    (slot.root / "datei").write_text("x")
    (slot.root / "link").symlink_to(slot.root / "usb")
    [found] = disks.found()
    assert (found.name, found.id) == ("usb", "") and 0 < found.free <= found.total


def test_without_mapping_there_is_nothing(monkeypatch, tmp_path):
    assert disks.found() == [] and not disks.mapped()
    monkeypatch.setenv("BACKUP_HUB_DISK_ROOT", str(tmp_path / "fehlt"))
    assert disks.found() == [] and not disks.mapped()


def test_set_up_gives_a_lasting_identity(slot):
    slot("a"), slot("b")
    first = disks.set_up("a")
    assert disks.set_up("a").id == first.id != disks.set_up("b").id
    slot.unplug("a")
    assert not disks.present(first.id)
    slot("a")
    assert disks.present(first.id) and disks.locate(first.id, "a").name == "a"


def test_disk_is_known_by_its_mark_not_by_its_folder(slot, disk):
    slot.unplug("platte")
    slot("platte2")
    shutil.copy(slot.root.parent / "abgezogen/platte" / MARKER, slot.root / "platte2" / MARKER)
    assert disks.locate(disk.id, "platte").name == "platte2"


@pytest.mark.parametrize("name", ["fehlt", "", "..", ".", "a/b", "/etc"])
def test_set_up_refuses_what_is_no_disk(slot, name):
    slot("usb")
    with pytest.raises(TargetMissing):
        disks.set_up(name)


def test_set_up_explains_missing_rights(slot):
    folder = slot("usb")
    folder.chmod(0o500)
    try:
        with pytest.raises(CloudError, match="chown 99:100"):
            disks.set_up("usb")
    finally:
        folder.chmod(0o700)
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("text", ["", "kaputt", "[]", "{}", '{"id": 7}', '{"id": "../x"}'])
def test_damaged_mark_is_no_identity(slot, disk, text):
    (slot.root / "platte" / MARKER).write_text(text)
    assert disks.found()[0].id == "" and not disks.present(disk.id)


def test_missing_and_doubled_disks_are_refused(slot, disk):
    slot("kopie")
    shutil.copy(slot.root / "platte" / MARKER, slot.root / "kopie" / MARKER)
    with pytest.raises(TargetProblem, match="dieselbe Kennung"):
        disks.locate(disk.id, "platte")
    slot.unplug("kopie"), slot.unplug("platte")
    with DiskClient(disk.id, "platte") as client, pytest.raises(TargetMissing, match="„platte“ ist nicht angeschlossen"):
        client.check_session()


# --- Schreiben

def test_files_arrive_readable_with_their_date(slot, client, tmp_path):
    paths = [make(tmp_path / "q", n, t) for n, t in (("a.txt", "hallo"), ("leer.txt", ""), ("Übergröße ß 🎄.txt", "u"), ("-x [1]*.txt", "s"))]
    assert client.check_session() is True
    assert client.upload_many(paths, f"{NOW}/sub") == {}
    assert files(slot) == {f"aktuell/docs/sub/{p.name}": p.read_bytes() for p in paths}
    nodes = {n.name: n for n in client.nodes(f"{NOW}/sub")}
    assert {(n.kind, n.size) for n in nodes.values()} == {("file", 5), ("file", 0), ("file", 1)}
    assert all(n.mtime == 1_700_000_000.25 for n in nodes.values()) and len({n.uid for n in nodes.values()}) == 4


def test_nothing_is_ever_overwritten(slot, client, tmp_path):
    client.upload(make(tmp_path / "q", "a.txt", "eins"), NOW)
    client.ensure_folder(OLD)
    failed = client.upload_many([make(tmp_path / "q", "a.txt", "zwei"), make(tmp_path / "q", "b.txt", "b")], NOW)
    assert list(failed) == ["a.txt"] and files(slot) == {"aktuell/docs/a.txt": b"eins", "aktuell/docs/b.txt": b"b"}
    client.upload(make(tmp_path / "q", "a.txt", "alt"), OLD)
    [node] = [n for n in client.nodes(NOW) if n.name == "a.txt"]
    assert "liegt schon" in client.archive_many({node.uid: f"{NOW}/a.txt"}, OLD)[node.uid]
    with pytest.raises(CloudError, match="liegt schon"):
        client.move(f"{NOW}/a.txt", OLD)
    assert files(slot)["alte-versionen/docs/2026-12-28_03-00-00/a.txt"] == b"alt"


def test_archive_moves_and_keeps_the_date(slot, client, tmp_path):
    client.upload_many([make(tmp_path / "q", n, n) for n in ("a", "b")], NOW)
    ids = {n.uid: f"{NOW}/{n.name}" for n in client.nodes(NOW)}
    assert client.archive_many(ids | {"fehlt": f"{NOW}/fehlt"}, OLD).keys() == {"fehlt"}
    assert client.nodes(NOW) == [] and {n.mtime for n in client.nodes(OLD)} == {1_700_000_000.25}
    client.move(f"{OLD}/a", NOW)
    assert client.exists(f"{NOW}/a") and not client.exists(f"{OLD}/a")


def test_files_reach_the_disk_before_they_count(client, tmp_path, monkeypatch):
    """Erst sichern, dann umbenennen: Ein Stromausfall hinterlässt nie eine halbe Datei unter ihrem richtigen Namen."""
    steps, fsync, rename = [], os.fsync, os.rename
    monkeypatch.setattr(os, "fsync", lambda fd: (steps.append(("fsync", os.readlink(f"/proc/self/fd/{fd}").rsplit("/", 1)[1])), fsync(fd)))
    monkeypatch.setattr(os, "rename", lambda a, b: (steps.append(("rename", str(b).rsplit("/", 1)[1])), rename(a, b)))
    client.ensure_folder(NOW)
    steps.clear()
    client.upload_many([make(tmp_path / "q", n, n) for n in ("a", "b")], NOW)
    assert [s for s, _ in steps].count("rename") == 2 and steps[-1] == ("fsync", "docs")
    assert [s for s, _ in steps].index("fsync") < [s for s, _ in steps].index("rename")


@pytest.mark.parametrize("code, kind, text", [
    (errno.ENOSPC, TargetProblem, "kein Platz"), (errno.EIO, TargetProblem, "Fehler"), (errno.EROFS, TargetProblem, "schreibgeschützt")])
def test_disk_errors_end_the_run(slot, client, tmp_path, monkeypatch, code, kind, text):
    client.ensure_folder(NOW)
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(code, os.strerror(code))))
    with pytest.raises(kind, match=text):
        client.upload_many([make(tmp_path / "q", "a", "a")], NOW)
    assert files(slot) == {}  # keine halben Dateien
    with pytest.raises(TargetProblem, match=text):
        client.check_session()  # auch der Rest des Laufs soll es nicht weiter versuchen


def test_single_file_problems_do_not_stop_the_others(slot, client, tmp_path, monkeypatch):
    good, gone, secret = (make(tmp_path / "q", n, n) for n in ("gut", "weg", "geheim"))
    gone.unlink()
    secret.chmod(0)
    long = make(tmp_path / "q", "x" * 250, "x")
    rename = os.rename
    monkeypatch.setattr(os, "rename", lambda a, b: rename(a, b) if len(str(b).rsplit("/", 1)[1]) < 200 else
                        (_ for _ in ()).throw(OSError(errno.EINVAL, "Invalid argument")))
    failed = client.upload_many([good, gone, secret, long], NOW)
    assert failed.keys() == {"weg", "geheim", long.name} and "Dateiname" in failed[long.name] and "NAS" in failed["geheim"]
    assert files(slot) == {"aktuell/docs/gut": b"gut"}


def test_file_that_changes_while_copying_is_not_kept(slot, client, tmp_path, monkeypatch):
    path = make(tmp_path / "q", "a", "a" * 10)
    utime = os.utime
    monkeypatch.setattr(os, "utime", lambda p, **k: (path.write_text("länger" * 9), utime(p, **k)))
    assert "geändert" in client.upload_many([path], NOW)["a"] and files(slot) == {}


def test_too_little_room_is_noticed_before_copying(slot, client, tmp_path, monkeypatch):
    client.check_session()
    monkeypatch.setattr(disks, "_free", lambda path: 3)
    assert client.room() == 0
    with pytest.raises(TargetProblem, match="kein Platz"):
        client.upload_many([make(tmp_path / "q", "a", "abcd")], NOW)
    assert files(slot) == {}


def test_cancel_works_within_a_large_file(slot, disk, tmp_path):
    cancel = threading.Event()
    with DiskClient(disk.id, disk.name, cancel) as client:
        client.ensure_folder(NOW)
        cancel.set()
        with pytest.raises(Cancelled):
            client.upload_many([make(tmp_path / "q", "a", "a")], NOW)
    assert files(slot) == {}


def test_leftovers_of_a_crash_are_removed(slot, disk, tmp_path):
    rest = make(slot.root / "platte/backup-hub/.unfertig", "alt", "halb")
    with DiskClient(disk.id, disk.name) as client:
        client.check_session(), client.inventory(NOW)
        assert rest.exists()  # nur ansehen ändert nichts
        client.upload(make(tmp_path / "q", "a", "a"), NOW)
    assert files(slot) == {"aktuell/docs/a": b"a"}


# --- Abgezogen, vertauscht, manipuliert

@pytest.mark.parametrize("act", [
    lambda c, p: c.upload_many([p], NOW), lambda c, p: c.ensure_folder(f"{NOW}/neu"), lambda c, p: c.nodes(NOW), lambda c, p: c.exists(f"{NOW}/a"),
    lambda c, p: c.move(f"{NOW}/a", OLD), lambda c, p: c.trash(OLD),
    lambda c, p: c.inventory(NOW), lambda c, p: c.room(), lambda c, p: c.check_session()])
def test_pulled_disk_is_noticed_at_every_step(slot, client, tmp_path, monkeypatch, act):
    """Der leere Einhängepunkt gehört dem NAS: Dort landete sonst alles im Arbeitsspeicher."""
    client.upload(make(tmp_path / "q", "a", "a"), NOW)
    slot.unplug()
    monkeypatch.setattr(disks, "_device", lambda path: -1)  # anderes Gerät als beim Öffnen
    with pytest.raises(TargetMissing, match="getrennt"):
        act(client, make(tmp_path / "q", "b", "b"))
    assert list((slot.root / "platte").iterdir()) == []


def test_symlinks_on_the_disk_lead_nowhere(slot, client, tmp_path):
    outside = tmp_path / "ausserhalb"
    outside.mkdir()
    client.ensure_folder("/backup-hub/aktuell")
    (slot.root / "platte/backup-hub/aktuell/docs").symlink_to(outside)
    for act in (lambda: client.upload_many([make(tmp_path / "q", "a", "a")], NOW), lambda: client.nodes(NOW), lambda: client.ensure_folder(f"{NOW}/x")):
        with pytest.raises(CloudError):
            act()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("path", ["/backup-hub/../x", "/backup-hub//x", "/backup-hub/./x", "/", "", "/anderes/x"])
def test_client_stays_in_its_folder(client, path):
    with pytest.raises(CloudError):
        client.ensure_folder(path)


@pytest.mark.parametrize("kept", ["alte-versionen", "geloeschte-versionen"])
def test_only_old_versions_can_be_deleted(slot, client, tmp_path, kept):
    old = f"/backup-hub/{kept}/docs/2026-12-28_03-00-00"
    client.upload(make(tmp_path / "q", "a", "a"), NOW)
    client.upload(make(tmp_path / "q", "a", "alt"), old)
    for path in (NOW, "/backup-hub", f"/backup-hub/{kept}", f"/backup-hub/{kept}/docs", f"{old}/../../../aktuell/docs"):
        with pytest.raises(CloudError):
            client.trash(path)
    client.trash(old)
    assert files(slot) == {"aktuell/docs/a": b"a"}
    with pytest.raises(NotFoundError):
        client.nodes(old)


# --- Lesen

def test_inventory_and_download(slot, client, tmp_path):
    assert client.inventory(NOW) == {}
    client.upload(make(tmp_path / "q", "a", "eins"), NOW)
    client.upload(make(tmp_path / "q", "b", "zwei!"), f"{NOW}/tief/er")
    (slot.root / "platte/backup-hub/aktuell/docs/link").symlink_to("a")
    assert client.inventory(NOW) == {"a": 4, "tief/er/b": 5}
    target = tmp_path / "ziel"
    target.mkdir()
    client.download_many([f"{NOW}/a", f"{NOW}/tief/er/b"], target)
    assert {p.name: p.read_text() for p in target.iterdir()} == {"a": "eins", "b": "zwei!"}
    with pytest.raises(NotFoundError):
        client.download_many([f"{NOW}/fehlt"], target)
    with pytest.raises(NotFoundError):
        client.nodes(f"{NOW}/fehlt")


@pytest.mark.parametrize("folds", [True, False])
def test_disk_tells_whether_it_knows_upper_case(slot, disk, folds):
    if folds:
        (slot.root / "platte" / MARKER.upper()).write_text("wie bei exFAT")
    with DiskClient(disk.id, disk.name) as client:
        client.check_session()
        assert client.info.folds_case is folds and "platte" in client.info.label
    assert json.loads((slot.root / "platte" / MARKER).read_text())["id"] == disk.id


def test_archive_tells_what_moved_before_the_disk_failed(slot, client, tmp_path, monkeypatch):
    client.upload_many([make(tmp_path / "q", n, n) for n in ("a", "b", "c")], NOW)
    rename = os.rename
    monkeypatch.setattr(os, "rename", lambda a, b: rename(a, b) if not str(b).endswith("/b") else (_ for _ in ()).throw(OSError(errno.EIO, "I/O")))
    assert client.archive_many({n: f"{NOW}/{n}" for n in ("a", "b", "c")}, OLD).keys() == {"b", "c"}
    with pytest.raises(TargetProblem, match="Fehler"):
        client.check_session()


# --- Beobachten

def test_watch_never_waits_for_a_hanging_disk(slot, monkeypatch):
    slot("usb")
    watch, gate, real = disks.Watch(patience=0.05), threading.Event(), disks.found
    assert [d.name for d in watch.look()] == ["usb"]
    monkeypatch.setattr(disks, "found", lambda: (gate.wait(5), real())[1])
    slot("zweite")
    assert [d.name for d in watch.look()] == [d.name for d in watch.look()] == ["usb"]
    gate.set()
    monkeypatch.setattr(disks, "found", real)
    end = time.monotonic() + 5
    while len(watch.look()) != 2:
        assert time.monotonic() < end, "neuer Stand kam nie an"
        time.sleep(0.01)
