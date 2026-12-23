"""Vollständige Auflistung eines NAS-Ordners und eines Cloud-Ordners in vergleichbarer Form."""
from __future__ import annotations

import os
import stat
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Generic, TypeVar

from protonback.diff import WORK_DIR
from protonback.proton import NotFoundError, ProtonClient


@dataclass(frozen=True)
class LocalFile:
    path: str  # echter Name relativ zur Wurzel
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class RemoteFile:
    path: str
    uid: str
    size: int
    mtime: float
    sha1: str  # "" wenn die Cloud keine Prüfsumme kennt
    mark: str  # ändert sich mit dem Inhalt


F = TypeVar("F", LocalFile, RemoteFile)


@dataclass
class Tree(Generic[F]):
    """Schlüssel sind relative Pfade in Unicode NFC, damit beide Seiten vergleichbar sind."""

    files: dict[str, F] = field(default_factory=dict)
    folders: dict[str, str] = field(default_factory=dict)  # Schlüssel -> echter Pfad
    unclear: set[str] = field(default_factory=set)  # vorhanden, aber nicht abgleichbar
    no_delete: set[str] = field(default_factory=set)  # Ordner mit Einträgen unbekannten Namens
    notes: list[str] = field(default_factory=list)

    def is_unclear(self, key: str) -> bool:
        parts = key.split("/")
        return any("/".join(parts[:i]) in self.unclear for i in range(1, len(parts) + 1))

    def place(self, key: str) -> str:
        """Echter Pfad für einen neuen Eintrag, passend zur Schreibweise vorhandener Ordner."""
        parent, _, name = key.rpartition("/")
        if not parent:
            return name
        return f"{self.folders.get(parent) or self.place(parent)}/{name}"

    def add(self, key: str, entry: F | str) -> None:
        if key in self.files or key in self.folders or key in self.unclear:
            self.files.pop(key, None)
            self.folders.pop(key, None)
            self.unclear.add(key)
            self.notes.append(f"Name doppelt vorhanden: {key}")
        elif isinstance(entry, str):
            self.folders[key] = entry
        else:
            self.files[key] = entry


def nfc(path: str) -> str:
    return unicodedata.normalize("NFC", path)


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def scan_local(root: Path) -> Tree[LocalFile]:
    """Wirft OSError, sobald ein Ordner nicht lesbar ist: Nicht Lesbares ist nicht gelöscht."""
    tree: Tree[LocalFile] = Tree()
    pending = [""]
    while pending:
        folder = pending.pop()
        with os.scandir(root / folder) as entries:
            for entry in entries:
                path = _join(folder, entry.name)
                try:
                    path.encode()
                except UnicodeEncodeError:
                    printable = path.encode(errors="backslashreplace").decode()
                    tree.notes.append(f"Name ist kein gültiges UTF-8: {printable}")
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue  # zwischen Auflisten und stat gelöscht
                if entry.name == WORK_DIR:
                    tree.unclear.add(nfc(path))
                elif stat.S_ISDIR(st.st_mode):
                    tree.add(nfc(path), path)
                    pending.append(path)
                elif stat.S_ISREG(st.st_mode):
                    tree.add(nfc(path), LocalFile(path, st.st_size, st.st_mtime_ns))
                else:
                    tree.unclear.add(nfc(path))
                    tree.notes.append(f"Symlink oder Sonderdatei: {path}")
    return tree


def walk_remote(client: ProtonClient, root: str, workers: int = 4) -> Tree[RemoteFile] | None:
    """None, wenn der Ordner selbst fehlt. Jeder andere Fehler beim Auflisten wird geworfen."""
    root = root.rstrip("/")
    tree: Tree[RemoteFile] = Tree()
    try:
        level = [("", client.nodes(root))]
    except NotFoundError:
        return None
    with ThreadPoolExecutor(workers) as pool:
        while level:
            folders = [path for folder, nodes in level for path in _add_nodes(tree, folder, nodes)]
            level = list(zip(folders, pool.map(lambda path: client.nodes(f"{root}/{path}"), folders)))
    return tree


def _add_nodes(tree: Tree[RemoteFile], folder: str, nodes: list[dict]) -> list[str]:
    """Trägt den Inhalt eines Cloud-Ordners ein und liefert dessen Unterordner."""
    subfolders = []
    for node in nodes:
        name = node.get("name") or {}
        if not name.get("ok"):
            tree.no_delete.add(nfc(folder))
            tree.notes.append(f"Name nicht entschlüsselbar in der Cloud: {folder or '/'}")
            continue
        value = name["value"]
        if value in ("", ".", "..") or "/" in value or "\0" in value:
            tree.no_delete.add(nfc(folder))
            tree.notes.append(f"Cloud-Name auf dem NAS nicht möglich: {_join(folder, value)!r}")
            continue
        path = _join(folder, value)
        if value == WORK_DIR:
            tree.unclear.add(nfc(path))
        elif node.get("type") == "folder":
            tree.add(nfc(path), path)
            subfolders.append(path)
        elif entry := _remote_file(path, node):
            tree.add(nfc(path), entry)
        else:
            tree.unclear.add(nfc(path))
            tree.notes.append(f"Kein gewöhnliches Dokument in der Cloud: {path}")
    return subfolders


def _remote_file(path: str, node: dict) -> RemoteFile | None:
    revision = node.get("activeRevision") or {}
    if node.get("type") != "file" or not revision.get("uid"):
        return None
    if str(node.get("mediaType")).startswith("application/vnd.proton."):
        return None  # Proton Docs und Sheets lassen sich nicht herunterladen
    sha1 = (revision.get("claimedDigests") or {}).get("sha1") or ""
    moment = revision.get("claimedModificationTime") or revision.get("creationTime") or node.get("creationTime")
    return RemoteFile(path, node["uid"], int(revision.get("claimedSize") or 0),
                      datetime.fromisoformat(moment).timestamp() if moment else 0.0,
                      sha1, sha1 or f"rev:{revision['uid']}")
