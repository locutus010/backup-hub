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


def _literal(local: Path) -> str:
    """Die CLI deutet lokale Pfade mit [ * ? { als Suchmuster; hier trifft das Muster genau den Pfad."""
    text = str(local)
    if not re.search(r"[\[*?{]", text):
        return text
    if "\\" in text or re.search(r"\{.*(,|\.\.).*\}", text):
        raise UnsupportedNameError(f"Name kann von der Proton-CLI nicht hochgeladen werden, bitte umbenennen: {text}")
    return re.sub(r"[\[*?{]", r"[\g<0>]", text)


def _failures(stdout: str) -> str:
    """Gründe aus dem JSON-Bericht eines Uploads; stderr nennt dort nur die Anzahl."""
    try:
        return "; ".join(str(f["error"]) for f in json.loads(stdout)["failures"])
    except (ValueError, KeyError, TypeError):
        return ""


class ProtonClient:
    def __init__(self, binary: str | None = None):
        self.binary = binary or default_binary()
        self._known_folders: set[str] = set()

    def _run(self, *args: str, timeout: int = QUERY_TIMEOUT) -> str:
        try:
            proc = subprocess.run([self.binary, *args], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except OSError as exc:
            raise ProtonError(f"proton-drive nicht ausführbar ({self.binary}): {exc}")
        except subprocess.TimeoutExpired:
            raise ProtonError(f"Zeitüberschreitung bei: {' '.join(args[:2])}")
        if proc.returncode != 0:
            err = _failures(proc.stdout) or (proc.stderr or proc.stdout).strip()
            low = err.lower()
            if any(h in low for h in AUTH_HINTS):
                raise AuthError(err)
            if "node not found" in low:
                raise NotFoundError(err)
            raise ProtonError(err or f"proton-drive Exit-Code {proc.returncode}")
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
        self._run("filesystem", "upload", "-j", "-f", "create-new-revision", "-d", "merge",
                  _literal(local), remote_dir, timeout=TRANSFER_TIMEOUT)

    def download(self, remote_path: str, local_dir: Path) -> None:
        self._run("filesystem", "download", "-f", "rename", "-d", "merge",
                  remote_path, str(local_dir), timeout=TRANSFER_TIMEOUT)

    def move(self, remote_path: str, remote_dir: str) -> None:
        self._change("move", remote_path, remote_dir)

    def trash(self, remote_path: str) -> None:
        self._change("trash", remote_path)

    def folder_size(self, remote_path: str) -> int:
        return int(self._json("filesystem", "size", "-j", remote_path)["size"])
