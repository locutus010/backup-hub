from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from backup_hub import clis
from backup_hub.cloud import CLOUDS, Access, AuthError, Cloud, CloudError, Node, NotFoundError, Photo, Photos, UnsupportedNameError

QUERY_TIMEOUT = 300
LOGOUT_TIMEOUT = 30
TRANSFER_TIMEOUT = 24 * 3600
TIMELINE_TIMEOUT = 3600  # rund 100 Fotos je Sekunde
NODE_BATCH = 50
BUSY_TRIES = 4
BUSY_SLEEP = 0.5
RENAMED = re.compile(r'["\\:?<>|*\x00-\x1f]')  # macht die CLI beim Download zu _
REPEATABLE = ("list", "info", "timeline", "download")
# Mehr darf der Zugang zu den Fotos nicht aufrufen.
READING = {("filesystem", "list"), ("filesystem", "info"), ("photo", "timeline"), ("photo", "download")}
NO_THUMBNAIL = "--skip-thumbnails"  # dazu rät die CLI, wenn sie eine Bilddatei nicht lesen kann, etwa TIFF oder eine leere
AUTH_HINTS = ("need to login", "not logged in", "unauthorized", "session expired")


def literal_path(local: Path) -> str:
    """Die CLI deutet lokale Pfade mit [ * ? { als Suchmuster; hier trifft das Muster genau den Pfad."""
    text = str(local)
    if not re.search(r"[\[*?{]", text):
        return text
    if "\\" in text or re.search(r"\{.*(,|\.\.).*\}", text):
        raise UnsupportedNameError(f"Name kann von der Proton-CLI nicht hochgeladen werden, bitte umbenennen: {text}")
    return re.sub(r"[\[*?{]", r"[\g<0>]", text)


def _error(text: str) -> CloudError:
    low = text.lower()
    if any(h in low for h in AUTH_HINTS):
        return AuthError(text)
    if "node not found" in low:
        return NotFoundError(text)
    return CloudError(text)


def _login_files() -> list[Path]:
    """Anmeldung und Zwischenspeicher der CLI, soweit sie als Dateien vorliegen (im Container immer)."""
    if os.environ.get("PROTON_DRIVE_CREDENTIALS_STORE", "").lower() != "unsafe_file":
        return []
    own = os.environ.get("PROTON_DRIVE_CACHE_DIR")
    data, cache = [Path(own) if own else Path(os.environ.get(name) or Path.home() / usual) / "proton-drive-cli"
                   for name, usual in (("XDG_DATA_HOME", ".local/share"), ("XDG_CACHE_HOME", ".cache"))]
    return [path for path in (data / "auth-session.json", *cache.glob("cache-*.sqlite*")) if path.exists()]


def forget_login() -> None:
    """Meldet die CLI ab. Ohne Netz bricht „auth logout" ab und lässt die Anmeldung liegen, deshalb wird nachgeräumt."""
    try:
        done = subprocess.run([clis.binary("proton"), "auth", "logout"], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=LOGOUT_TIMEOUT).returncode == 0
    except (CloudError, OSError, subprocess.TimeoutExpired):
        done = False
    left = _login_files()
    if not done and not left:
        raise CloudError("Abmelden bei Proton gescheitert, die Anmeldung besteht noch. Versuche es später noch einmal.")
    try:
        for path in left:
            path.unlink(missing_ok=True)
    except OSError as exc:
        raise CloudError(f"Die Anmeldung bei Proton ließ sich nicht löschen: {exc.strerror}")


class _Cli(Access):
    """Aufrufe der Proton-CLI."""

    info = CLOUDS["proton"]

    def __init__(self, binary: str | None = None, cancel: threading.Event | None = None):
        super().__init__(cancel)
        self._binary = binary

    def _exec(self, *args: str, timeout: int) -> subprocess.CompletedProcess[str]:
        binary = self._binary or clis.binary("proton")
        try:
            return subprocess.run([binary, *args], capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except OSError as exc:
            raise CloudError(f"proton-drive nicht ausführbar ({binary}): {exc}")
        except subprocess.TimeoutExpired:
            raise CloudError(f"Zeitüberschreitung bei: {' '.join(args[:2])}")

    def _run(self, *args: str, timeout: int = QUERY_TIMEOUT) -> str:
        proc = self._exec(*args, timeout=timeout)
        for _ in range(BUSY_TRIES - 1):
            # Parallele Aufrufe sperren kurz die Datenbank der CLI. Lesen lässt sich gefahrlos wiederholen.
            if proc.returncode == 0 or args[1] not in REPEATABLE or "SQLITE_BUSY" not in proc.stderr:
                break
            time.sleep(BUSY_SLEEP)
            proc = self._exec(*args, timeout=timeout)
        if proc.returncode != 0:
            raise _error((proc.stderr or proc.stdout).strip() or f"proton-drive Exit-Code {proc.returncode}")
        return proc.stdout

    def _json(self, *args: str, timeout: int = QUERY_TIMEOUT):
        out = self._run(*args, timeout=timeout)
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise CloudError(f"Unerwartete Ausgabe von proton-drive: {out[:200]}")

    def check_session(self) -> bool:
        try:
            self._run("filesystem", "list", "-j", "/")
        except AuthError:
            return False
        return True


class ProtonPhotos(_Cli, Photos):
    """Lädt Fotos aus der Zeitleiste. Jeder Befehl, der bei Proton etwas ändern könnte, scheitert hier schon vor dem Start."""

    def _exec(self, *args: str, timeout: int) -> subprocess.CompletedProcess[str]:
        if args[:2] not in READING:
            raise RuntimeError(f"Der Zugang zu den Fotos liest nur, nicht erlaubt: {' '.join(args[:2])}")
        return super()._exec(*args, timeout=timeout)

    def timeline(self) -> list[Photo]:
        self.check_cancelled()
        nodes = self._json("photo", "timeline", "-d", "-j", timeout=TIMELINE_TIMEOUT)
        if not isinstance(nodes, list):
            raise CloudError("Unerwartete Antwort auf timeline")
        return [_photo(node) for node in nodes if "missingUid" not in node]  # die sind seit dem Auflisten verschwunden

    def photo(self, uid: str) -> Photo:
        self.check_cancelled()
        node = self._json("filesystem", "info", "-j", f"/photos/{uid}")
        if not isinstance(node, dict) or node.get("uid") != uid:
            raise CloudError("Unerwartete Antwort auf info")
        return _photo(node)

    def fetch(self, group: list[Photo], folder: Path) -> dict[str, Path]:
        # Die CLI lädt gleichzeitig. Gleichnamige überschrieben sich dabei, gemeldet würde trotzdem Erfolg.
        calls: list[dict[str, Photo]] = []
        for photo in group:
            name = RENAMED.sub("_", photo.name).replace("/", "_").lower()
            call = next((c for c in calls if name not in c), None)
            if call is None:
                calls.append(call := {})
            call[name] = photo
        got: dict[str, Path] = {}
        for number, call in enumerate(calls):
            target = folder / str(number)
            target.mkdir()
            try:
                self._run("photo", "download", "-j", "-c", "remove", *(f"/photos/{p.uid}" for p in call.values()), str(target),
                          timeout=TRANSFER_TIMEOUT)
            except AuthError:
                raise
            except CloudError:
                if len(group) == 1:
                    raise  # sonst gilt, was trotzdem ankam, den Rest versucht der Aufrufer einzeln
            files = {file.name.lower(): file for file in target.iterdir()}
            if len(call) == 1 and len(files) == 1:
                files = dict(zip(call, files.values()))  # auf den Namen kommt es dann nicht an
            got |= {photo.uid: files[name] for name, photo in call.items() if name in files}
        return got


class ProtonClient(_Cli, Cloud):
    def __init__(self, binary: str | None = None, cancel: threading.Event | None = None):
        super().__init__(binary, cancel)
        self._known_folders: set[str] = set()

    def _change(self, *args: str) -> None:
        """move und trash enden auch bei Fehlern mit Exit 0, nur das JSON sagt die Wahrheit."""
        report = self._json("filesystem", args[0], "-j", *args[1:])
        if not isinstance(report, list) or not report:
            raise CloudError(f"Unerwartete Antwort auf {args[0]}: {report}")
        for item in report:
            if item.get("ok") is not True:
                raise CloudError(f"{args[0]} fehlgeschlagen: {item.get('error', item)}")

    def _nodes(self, remote_path: str) -> list[Node]:
        nodes = self._json("filesystem", "list", "-j", remote_path)
        if not isinstance(nodes, list):
            raise CloudError(f"Unerwartete Antwort auf list: {str(nodes)[:200]}")
        return [_node(node) for node in nodes]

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
                try:
                    self._run("filesystem", "create-folder", "/" + "/".join(parts[:i - 1]), parts[i - 1])
                except AuthError:
                    raise
                except CloudError:
                    if not self.exists(path):
                        raise  # sonst war ein gleichzeitiger Lauf schneller
            self._known_folders.add(path)

    def upload(self, local: Path, remote_dir: str) -> None:
        failed = self.upload_many([local], remote_dir)
        if failed:
            raise _error(failed[local.name])

    def upload_many(self, paths: list[Path], remote_dir: str) -> dict[str, str]:
        """Lädt Dateien eines Ordners gemeinsam hoch und liefert {Dateiname: Grund} der gescheiterten.

        Geht die Rechnung im Bericht der CLI nicht auf, gilt nichts als gesichert (CloudError).
        """
        failed = self._upload(paths, remote_dir)
        plain = [p for p in paths if NO_THUMBNAIL in failed.get(p.name, "")]
        if plain:  # ohne Vorschaubild lädt die CLI die Datei sonst gar nicht hoch
            for path in plain:
                del failed[path.name]
            try:
                failed |= self._upload(plain, remote_dir, "-t")
            except CloudError as exc:  # was der erste Aufruf geschafft hat, bleibt geschafft
                failed |= {path.name: str(exc) for path in plain}
        return failed

    def _upload(self, paths: list[Path], remote_dir: str, *options: str) -> dict[str, str]:
        proc = self._exec("filesystem", "upload", "-j", "-f", "create-new-revision", "-d", "merge", *options,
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

    def download_many(self, remote_paths: list[str], local_dir: Path) -> None:
        plain = [p for p in remote_paths if not RENAMED.search(p.rsplit("/", 1)[1])]
        if plain:
            self._download(plain, local_dir)
        for path in remote_paths:
            if path not in plain:  # einzeln, denn „a?" und „a*" hießen lokal beide „a_"
                with tempfile.TemporaryDirectory(dir=local_dir) as tmp:
                    self._download([path], Path(tmp))
                    for file in Path(tmp).iterdir():
                        file.rename(local_dir / path.rsplit("/", 1)[1])

    def _download(self, remote_paths: list[str], local_dir: Path) -> None:
        self._run("filesystem", "download", "-j", "-f", "remove", "-d", "merge",
                  *remote_paths, str(local_dir), timeout=TRANSFER_TIMEOUT)

    def move(self, remote_path: str, remote_dir: str) -> None:
        self._change("move", remote_path, remote_dir)

    def trash(self, remote_path: str) -> None:
        self._change("trash", remote_path)

    def trash_many(self, items: dict[str, str]) -> dict[str, str]:
        return self._many("trash", items)  # fehlende sind schon weg, Ziel erreicht

    def archive_many(self, items: dict[str, str], target_dir: str) -> dict[str, str]:
        self.ensure_folder(target_dir)
        return self._many("copy", items, target_dir, missing="in der Cloud nicht gefunden")

    def _many(self, command: str, items: dict[str, str], *target: str, missing: str | None = None) -> dict[str, str]:
        failed: dict[str, str] = {}
        uids = [*items]
        for start in range(0, len(uids), NODE_BATCH):
            batch = {uid: items[uid] for uid in uids[start:start + NODE_BATCH]}
            try:
                failed |= self._batch(command, batch, *target)
            except AuthError:
                raise
            except NotFoundError:
                if len(batch) > 1:  # nur einer fehlt, die anderen einzeln
                    for uid, path in batch.items():
                        failed |= self._many(command, {uid: path}, *target, missing=missing)
                elif missing:
                    failed |= {uid: missing for uid in batch}
            except CloudError as exc:
                failed |= {uid: str(exc) for uid in batch}
        return failed

    def _batch(self, command: str, items: dict[str, str], *target: str) -> dict[str, str]:
        report = self._json("filesystem", command, "-j", *items.values(), *target)
        if not isinstance(report, list):
            raise CloudError(f"Unerwartete Antwort auf {command}: {report}")
        done = {item.get("uid"): item for item in report}
        return {uid: str(done.get(uid, {}).get("error", "keine Bestätigung von der CLI"))
                for uid in items if done.get(uid, {}).get("ok") is not True}

    def uploaded_mark(self, path: str, size: int, sha1: str) -> str:
        return sha1  # die CLI legt sie beim Hochladen ab

    def name_problem(self, local: Path) -> str | None:
        try:
            literal_path(local)
        except UnsupportedNameError as exc:
            return str(exc)
        return None


def _node(raw: dict) -> Node:
    name, revision = raw.get("name") or {}, raw.get("activeRevision") or {}
    kind = "folder" if raw.get("type") == "folder" else "file"
    # Proton Docs und Sheets lassen sich nicht herunterladen
    if kind == "file" and (raw.get("type") != "file" or not revision.get("uid")
                           or str(raw.get("mediaType")).startswith("application/vnd.proton.")):
        kind = "other"
    sha1 = (revision.get("claimedDigests") or {}).get("sha1") or ""
    moment = revision.get("claimedModificationTime") or revision.get("creationTime") or raw.get("creationTime")
    return Node(name.get("value") if name.get("ok") else None, kind, raw.get("uid", ""),
                int(revision.get("claimedSize") or 0), datetime.fromisoformat(moment).timestamp() if moment else 0.0,
                sha1, sha1 or (f"rev:{revision['uid']}" if revision.get("uid") else ""))


def _photo(raw: dict) -> Photo:
    name, revision, details = raw.get("name") or {}, raw.get("activeRevision") or {}, raw.get("photo") or {}
    moment = details.get("captureTime") or raw.get("creationTime")
    # Ein nicht entschlüsselbarer Name ist kein Grund, das Foto nicht zu sichern.
    substitute = f"Foto-{hashlib.sha1(raw['uid'].encode()).hexdigest()[:8]}{mimetypes.guess_extension(str(raw.get('mediaType'))) or ''}"
    return Photo(raw["uid"], (name.get("value") if name.get("ok") else None) or substitute, int(revision.get("claimedSize") or 0),
                 (revision.get("claimedDigests") or {}).get("sha1") or "",
                 datetime.fromisoformat(moment).timestamp() if moment else 0.0, tuple(details.get("relatedPhotoNodeUids") or ()))
