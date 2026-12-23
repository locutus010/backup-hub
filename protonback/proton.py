from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

QUERY_TIMEOUT = 300
TRANSFER_TIMEOUT = 24 * 3600
AUTH_HINTS = ("need to login", "not logged in", "unauthorized", "session expired")


class ProtonError(Exception):
    pass


class AuthError(ProtonError):
    pass


class NotFoundError(ProtonError):
    pass


class UnsupportedNameError(ProtonError):
    pass


@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0


def default_binary() -> str:
    env = os.environ.get("PROTON_DRIVE_CLI")
    if env:
        return env
    found = shutil.which("proton-drive")
    return found or str(Path.home() / ".local" / "bin" / "proton-drive")


def literal_path(local: Path) -> str:
    """Die CLI deutet lokale Pfade mit [ * ? { als Suchmuster; hier trifft das Muster genau den Pfad."""
    text = str(local)
    if not re.search(r"[\[*?{]", text):
        return text
    if "\\" in text or re.search(r"\{.*(,|\.\.).*\}", text):
        raise UnsupportedNameError(f"Name kann von der Proton-CLI nicht hochgeladen werden, bitte umbenennen: {text}")
    return re.sub(r"[\[*?{]", r"[\g<0>]", text)


def _error(text: str) -> ProtonError:
    low = text.lower()
    if any(h in low for h in AUTH_HINTS):
        return AuthError(text)
    if "node not found" in low:
        return NotFoundError(text)
    return ProtonError(text)


class ProtonClient:
    def __init__(self, binary: str | None = None):
        self.binary = binary or default_binary()
        self._known_folders: set[str] = set()

    def _exec(self, *args: str, timeout: int) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run([self.binary, *args], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except OSError as exc:
            raise ProtonError(f"proton-drive nicht ausführbar ({self.binary}): {exc}")
        except subprocess.TimeoutExpired:
            raise ProtonError(f"Zeitüberschreitung bei: {' '.join(args[:2])}")

    def _run(self, *args: str, timeout: int = QUERY_TIMEOUT) -> str:
        proc = self._exec(*args, timeout=timeout)
        if proc.returncode != 0:
            raise _error((proc.stderr or proc.stdout).strip() or f"proton-drive Exit-Code {proc.returncode}")
        return proc.stdout

    def _json(self, *args: str):
        out = self._run(*args)
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise ProtonError(f"Unerwartete Ausgabe von proton-drive: {out[:200]}")

    def _change(self, *args: str) -> None:
        """move und trash enden auch bei Fehlern mit Exit 0, nur das JSON sagt die Wahrheit."""
        report = self._json("filesystem", args[0], "-j", *args[1:])
        if not isinstance(report, list) or not report:
            raise ProtonError(f"Unerwartete Antwort auf {args[0]}: {report}")
        for item in report:
            if item.get("ok") is not True:
                raise ProtonError(f"{args[0]} fehlgeschlagen: {item.get('error', item)}")

    def check_session(self) -> bool:
        try:
            self._run("filesystem", "list", "-j", "/")
        except AuthError:
            return False
        return True

    def list(self, remote_path: str) -> list[RemoteEntry]:
        base = remote_path.rstrip("/")
        result = []
        for node in self._json("filesystem", "list", "-j", remote_path):
            name = node.get("name", {})
            if not name.get("ok"):
                continue
            value = name["value"]
            size = (node.get("activeRevision") or {}).get("claimedSize") or 0
            result.append(RemoteEntry(value, f"{base}/" + value.replace("/", "\\/"),
                                      node.get("type") == "folder", int(size)))
        return result

    def exists(self, remote_path: str) -> bool:
        try:
            self._run("filesystem", "info", "-j", remote_path)
        except NotFoundError:
            return False
        return True

    def ensure_folder(self, remote_path: str) -> None:
        parts = remote_path.strip("/").split("/")
        for i in range(2, len(parts) + 1):
            path = "/" + "/".join(parts[:i])
            if path in self._known_folders:
                continue
            if not self.exists(path):
                self._run("filesystem", "create-folder", "/" + "/".join(parts[:i - 1]), parts[i - 1])
            self._known_folders.add(path)

    def upload(self, local: Path, remote_dir: str) -> None:
        failed = self.upload_many([local], remote_dir)
        if failed:
            raise _error(failed[local.name])

    def upload_many(self, paths: list[Path], remote_dir: str) -> dict[str, str]:
        """Lädt Dateien eines Ordners gemeinsam hoch und liefert {Dateiname: Grund} der gescheiterten.

        Geht die Rechnung im Bericht der CLI nicht auf, gilt nichts als gesichert (ProtonError).
        """
        proc = self._exec("filesystem", "upload", "-j", "-f", "create-new-revision", "-d", "merge",
                          *map(literal_path, paths), remote_dir, timeout=TRANSFER_TIMEOUT)
        text = (proc.stderr or proc.stdout).strip()
        try:
            report = json.loads(proc.stdout)
            failed = {f["name"]: str(f["error"]) for f in report["failures"]}
            handled = report["transferredItems"] + report["skippedItems"] + len(failed)
        except (ValueError, KeyError, TypeError):
            raise _error(text or f"proton-drive Exit-Code {proc.returncode}")
        known = failed.keys() <= {p.name for p in paths}
        if handled != len(paths) or not known or bool(failed) != bool(proc.returncode):
            raise _error(f"Upload-Bericht unvollständig: {text}")
        return failed

    def download(self, remote_path: str, local_dir: Path) -> None:
        self._run("filesystem", "download", "-f", "rename", "-d", "merge",
                  remote_path, str(local_dir), timeout=TRANSFER_TIMEOUT)

    def move(self, remote_path: str, remote_dir: str) -> None:
        self._change("move", remote_path, remote_dir)

    def trash(self, remote_path: str) -> None:
        self._change("trash", remote_path)

    def folder_size(self, remote_path: str) -> int:
        return int(self._json("filesystem", "size", "-j", remote_path)["size"])
