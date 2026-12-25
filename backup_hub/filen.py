"""Filen über den WebDAV-Server der Filen-CLI. Die Befunde dazu stehen in docs/filen-cli-findings.md."""
from __future__ import annotations

import atexit
import base64
import http.client
import logging
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import BinaryIO, Iterator
from urllib.parse import quote, unquote

from backup_hub import clis
from backup_hub.cloud import CLOUDS, AuthError, Cloud, CloudError, Node, NotFoundError

AUTH_FILE = ".filen-cli-auth-config"
HOST = "127.0.0.1"
START_TIMEOUT = 60
QUERY_TIMEOUT = 300
TRANSFER_TIMEOUT = 24 * 3600
WORKERS = 4
BLOCK = 1024 * 1024
CHECK_SLEEP = 2.0
UNREADABLE = "CANNOT_DECRYPT_NAME_"
DAV = "{DAV:}"

log = logging.getLogger("backup_hub.filen")


_running: set[subprocess.Popen] = set()
_running_lock = threading.Lock()
_ending = False


@atexit.register
def _end_servers() -> None:
    """Beim Programmende bleiben Hintergrund-Threads einfach stehen, ihr Server mit Zugang zur Cloud liefe sonst weiter."""
    global _ending
    with _running_lock:
        _ending = True
        for server in _running:
            server.terminate()


def data_dir() -> Path | None:
    """Der eigene Datenordner der CLI, im Container unter /config. Ohne ihn gilt die Anmeldung dieses Rechners."""
    folder = os.environ.get("FILEN_CLI_DATA_DIR")
    return Path(folder) if folder else None


def _size(fh: BinaryIO) -> int:
    return os.fstat(fh.fileno()).st_size


def _split(path: str) -> tuple[str, str]:
    folder, _, name = path.rstrip("/").rpartition("/")
    return folder, name


def _match(nodes: list[Node], name: str) -> Node | None:
    """Filen kennt bei Namen keinen Unterschied zwischen Groß- und Kleinschreibung."""
    alike = [n for n in nodes if n.name is not None and n.name.lower() == name.lower()]
    return next((n for n in alike if n.name == name), alike[0] if alike else None)


class FilenClient(Cloud):
    info = CLOUDS["filen"]

    def __init__(self, cancel: threading.Event | None = None):
        super().__init__(cancel)
        self._lock = threading.Lock()
        self._server: subprocess.Popen | None = None
        self._output: BinaryIO | None = None
        self._empty: tempfile.TemporaryDirectory | None = None
        self._port = 0
        self._password = secrets.token_urlsafe(24)
        self._folders: dict[str, str] = {}  # kleingeschriebener Pfad -> echter Pfad
        self._marks: dict[str, tuple[int, str]] = {}  # Pfad -> Größe und Kennung des letzten Uploads

    # --- Der Server

    def close(self) -> None:
        with self._lock:
            self._stop()
            if self._empty:
                self._empty.cleanup()
                self._empty = None

    def _stop(self) -> None:
        if self._server and self._server.poll() is None:
            self._server.terminate()  # SIGINT ignorieren Unterprozesse, wenn eine Shell uns im Hintergrund gestartet hat
            try:
                self._server.wait(10)
            except subprocess.TimeoutExpired:
                self._server.kill()
                self._server.wait()
        with _running_lock:
            _running.discard(self._server)
        if self._output:
            self._output.close()
        self._server = self._output = None

    def _ready(self) -> int:
        """Port des laufenden Servers. Jeder Client hat seinen eigenen, so beginnt er ohne alten Zwischenspeicher."""
        with self._lock:
            if self._server and self._server.poll() is None:
                return self._port
            self._stop()
            command, cwd = self._command()
            with socket.socket() as probe:
                probe.bind((HOST, 0))
                self._port = probe.getsockname()[1]
            self._output = tempfile.TemporaryFile()  # enthält die Mailadresse, wird nur ausgewertet
            try:
                with _running_lock:
                    if _ending:
                        raise CloudError("Backup Hub wird beendet.")
                    self._server = subprocess.Popen(
                        [*command, "webdav", "--w-user", "hub", "--w-password", self._password, "--w-hostname", HOST,
                         "--w-port", str(self._port)],
                        cwd=cwd, stdin=subprocess.DEVNULL, stdout=self._output, stderr=subprocess.STDOUT)
                    _running.add(self._server)
            except OSError as exc:
                raise CloudError(f"Filen-CLI nicht ausführbar: {exc.strerror}")
            try:
                self._wait_until_ready()
            except BaseException:
                self._stop()
                raise
            return self._port

    def _command(self) -> tuple[list[str], Path]:
        folder = data_dir()
        # Ohne Anmeldung fragte die CLI nach und wartete ohne Ende.
        if folder and not (folder / AUTH_FILE).is_file():
            raise AuthError("Filen ist nicht verbunden.")
        if not folder:
            # Die CLI sucht auch im Arbeitsordner nach einer Anmeldung, deshalb ein leerer.
            self._empty = self._empty or tempfile.TemporaryDirectory(prefix="backup-hub-")
            folder = Path(self._empty.name)
        return [clis.binary("filen"), "--skip-update"], folder

    def _wait_until_ready(self) -> None:
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end:
            try:
                socket.create_connection((HOST, self._port), 1).close()
                return
            except OSError:
                pass
            ended = self._server.poll() is not None
            self._output.seek(0)
            said = self._output.read(64 * 1024).decode(errors="replace")
            self._output.seek(0, os.SEEK_END)
            if "invalid API key" in said:
                raise AuthError("Die Anmeldung bei Filen gilt nicht mehr.")
            if "enter your Filen credentials" in said:
                if "trying to login from" in said:
                    raise CloudError("Filen lässt sich gerade nicht erreichen.")
                raise AuthError("Filen ist nicht verbunden.")
            if ended:
                raise CloudError(f"Die Filen-CLI hat sich beendet (Exit-Code {self._server.returncode}).")
            time.sleep(0.05)
        raise CloudError("Die Filen-CLI antwortet nicht.")

    @contextmanager
    def _call(self, method: str, path: str, headers: dict[str, str] | None = None, body: bytes | Iterator[bytes] = b"",
              length: int | None = None, timeout: float = QUERY_TIMEOUT) -> Iterator[http.client.HTTPResponse]:
        port = self._ready()
        token = base64.b64encode(f"hub:{self._password}".encode()).decode()
        connection = http.client.HTTPConnection(HOST, port, timeout=timeout)
        try:
            connection.putrequest(method, quote(path) or "/")
            for name, value in ({"Authorization": f"Basic {token}", "Connection": "close",
                                 "Content-Length": str(len(body) if length is None else length)} | (headers or {})).items():
                connection.putheader(name, value)
            connection.endheaders()
            for block in [body] if isinstance(body, bytes) else body:
                connection.send(block)
            yield connection.getresponse()
        except (http.client.HTTPException, ConnectionError, TimeoutError, socket.timeout) as exc:
            raise CloudError(f"Verbindung zur Filen-CLI unterbrochen ({type(exc).__name__}).")
        finally:
            connection.close()

    def _request(self, method: str, path: str, headers: dict[str, str] | None = None,
                 body: bytes = b"") -> tuple[int, bytes]:
        with self._call(method, path, headers, body) as answer:
            return answer.status, answer.read()

    def _expect(self, what: str, status: int, *good: int) -> None:
        if status == 404:
            raise NotFoundError(f"{what}: in der Cloud nicht gefunden")
        if status not in good:
            raise CloudError(f"{what}: Filen meldet einen Fehler (Status {status})")

    # --- Ansehen

    def check_session(self) -> bool:
        try:
            self._list("")
        except AuthError:
            return False
        return True

    def _nodes(self, path: str) -> list[Node]:
        return self._list(self._folder(path))

    def _list(self, real: str) -> list[Node]:
        """Aktueller Inhalt eines Ordners unter seinem echten Pfad."""
        status, body = self._request("PROPFIND", real, {"Depth": "1"})
        self._expect("Auflisten", status, 207)
        entries = self._parse(body)
        if entries[0].kind != "folder":
            raise NotFoundError("Auflisten: das ist kein Ordner")
        for node in entries[1:]:
            if node.kind == "folder" and node.name:
                self._folders[f"{real}/{node.name}".lower()] = f"{real}/{node.name}"
        return entries[1:]

    @staticmethod
    def _parse(body: bytes) -> list[Node]:
        try:
            nodes = []
            for item in ET.fromstring(body).findall(f"{DAV}response"):
                prop = item.find(f"{DAV}propstat/{DAV}prop")
                name, uid = unquote(prop.findtext(f"{DAV}displayname") or ""), prop.findtext(f"{DAV}getetag")
                folder = prop.find(f"{DAV}resourcetype/{DAV}collection") is not None
                if not uid:
                    raise ValueError("Kennung fehlt")
                nodes.append(Node(None if name.startswith(UNREADABLE) else name, "folder" if folder else "file", uid,
                                  0 if folder else int(prop.findtext(f"{DAV}getcontentlength")),
                                  parsedate_to_datetime(prop.findtext(f"{DAV}getlastmodified")).timestamp(),
                                  "", f"rev:{uid}"))
        except (ET.ParseError, AttributeError, TypeError, ValueError) as exc:
            raise CloudError(f"Unerwartete Antwort der Filen-CLI: {exc}")
        if not nodes:
            raise CloudError("Unerwartete Antwort der Filen-CLI: leere Liste")
        return nodes

    def _folder(self, path: str) -> str:
        """Echter Pfad eines Ordners. Der Server sucht mit Unterschied, für Filen ist es trotzdem derselbe."""
        path = path.rstrip("/")
        if not path:
            return ""
        if path.lower() not in self._folders:
            above, name = _split(path)
            real = self._folder(above)
            node = _match([n for n in self._list(real) if n.kind == "folder"], name)
            if not node:
                raise NotFoundError(f"Ordner in der Cloud nicht gefunden: {path}")
            self._folders[path.lower()] = f"{real}/{node.name}"
        return self._folders[path.lower()]

    def exists(self, path: str) -> bool:
        above, name = _split(path)
        try:
            return _match(self._nodes(above), name) is not None
        except NotFoundError:
            return False

    def ensure_folder(self, path: str) -> None:
        path = path.rstrip("/")
        try:
            self._folder(path)
        except NotFoundError:
            above, name = _split(path)
            self.ensure_folder(above)
            real = self._folder(above)
            if _match(self._list(real), name):
                raise CloudError(f"In der Cloud liegt schon eine Datei mit dem Namen des Ordners: {path}")
            self._expect("Ordner anlegen", self._request("MKCOL", f"{real}/{name}")[0], 200, 201)
            self._folders[path.lower()] = f"{real}/{name}"

    # --- Hochladen

    def upload(self, local: Path, folder: str) -> None:
        failed = self.upload_many([local], folder)
        if failed:
            raise CloudError(failed[local.name])

    def upload_many(self, paths: list[Path], folder: str) -> dict[str, str]:
        self.ensure_folder(folder)
        real, self._marks = self._folder(folder), {}

        def send(local: Path) -> str | None:
            try:
                size, uid = self._upload(local, f"{real}/{local.name}")
            except AuthError:
                raise
            except (OSError, CloudError) as exc:
                return str(exc)
            self._marks[f"{folder.rstrip('/')}/{local.name}".lower()] = size, f"rev:{uid}"
            return None

        with ThreadPoolExecutor(WORKERS) as pool:
            reasons = list(pool.map(send, paths))
        return {path.name: reason for path, reason in zip(paths, reasons) if reason}

    def _upload(self, local: Path, target: str) -> tuple[int, str]:
        """Liefert Größe und Kennung der hochgeladenen Fassung."""
        with local.open("rb") as fh:
            size, mtime = _size(fh), os.fstat(fh.fileno()).st_mtime
            if size:
                with self._call("PUT", target, {"Content-Type": "application/octet-stream"}, _blocks(fh, size), size,
                                TRANSFER_TIMEOUT) as answer:
                    answer.read()
                    self._expect("Upload", answer.status, 200, 201, 204)
        if not size:
            self._upload_empty(target, mtime)
            there = _match(self._list(_split(target)[0]), _split(target)[1])
        else:
            # Gleich danach kommt die Antwort aus dem Speicher des Servers und meint sicher die eigene Fassung.
            status, body = self._request("PROPFIND", target, {"Depth": "0"})
            self._expect("Upload prüfen", status, 207)
            there = self._parse(body)[0]
        if not there or there.size != size:
            raise CloudError("Upload nicht bestätigt, die Größe in der Cloud stimmt nicht")
        if size:
            self._set_date(target, mtime)
        return size, there.uid

    def _upload_empty(self, target: str, mtime: float) -> None:
        """PUT meldet bei leeren Dateien Erfolg, legt sie aber nie in der Cloud ab."""
        command, cwd = self._command()
        with tempfile.TemporaryDirectory(prefix="backup-hub-") as tmp:
            source = Path(tmp) / "leer"
            source.touch()
            os.utime(source, (mtime, mtime))
            try:
                done = subprocess.run([*command, "--quiet", "upload", str(source), target], cwd=cwd, capture_output=True,
                                      stdin=subprocess.DEVNULL, timeout=QUERY_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise CloudError(f"Leere Datei nicht hochgeladen ({type(exc).__name__})")
        if done.returncode:
            raise CloudError(f"Leere Datei nicht hochgeladen (Exit-Code {done.returncode})")

    def _set_date(self, target: str, mtime: float) -> None:
        moment = datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="milliseconds")
        body = (f'<?xml version="1.0" encoding="utf-8"?><D:propertyupdate xmlns:D="DAV:"><D:set><D:prop>'
                f"<D:getlastmodified>{moment}</D:getlastmodified></D:prop></D:set></D:propertyupdate>").encode()
        try:
            status = self._request("PROPPATCH", target, {"Content-Type": "application/xml"}, body)[0]
            self._expect("Datum", status, 200, 207)
        except CloudError as exc:
            log.warning("Hochgeladen, aber ohne das ursprüngliche Änderungsdatum: %s (%s)", target, exc)

    def uploaded_mark(self, path: str, size: int, sha1: str) -> str:
        sent, mark = self._marks.get(path.lower(), (None, ""))
        if sent != size:
            raise CloudError("Upload nicht bestätigt, die Datei hat sich währenddessen geändert")
        return mark

    # --- Herunterladen

    def download_many(self, paths: list[str], folder: Path) -> None:
        listed: dict[str, list[Node]] = {}
        for path in paths:
            above, name = _split(path)
            if above not in listed:
                listed[above] = self._list(self._folder(above))
            node = _match([n for n in listed[above] if n.kind == "file"], name)
            if not node:
                raise NotFoundError(f"In der Cloud nicht gefunden: {path}")
            self._download(f"{self._folder(above)}/{node.name}", node.size, folder / name)

    def _download(self, real: str, size: int, target: Path) -> None:
        got = 0
        with target.open("wb") as out:
            if size:
                with self._call("GET", real, timeout=TRANSFER_TIMEOUT) as answer:
                    self._expect("Download", answer.status, 200)
                    while block := answer.read(BLOCK):
                        out.write(block)
                        got += len(block)
        if got != size:
            raise CloudError(f"Download unvollständig: {got} von {size} Bytes")

    # --- Verschieben und Löschen

    def archive_many(self, items: dict[str, str], folder: str) -> dict[str, str]:
        """Kopieren hieße bei Filen herunterladen und wieder hochladen, deshalb zieht die alte Fassung um."""
        self.ensure_folder(folder)
        there, missing, failed = self._unchanged(items)
        failed |= {uid: "in der Cloud nicht gefunden" for uid in missing}
        return failed | self._move(there, folder)

    def move(self, path: str, folder: str) -> None:
        above, name = _split(path)
        node = _match(self._list(self._folder(above)), name)
        if not node:
            raise NotFoundError(f"In der Cloud nicht gefunden: {path}")
        failed = self._move({node.uid: f"{self._folder(above)}/{node.name}"}, folder)
        if failed:
            raise CloudError(f"Verschieben fehlgeschlagen: {failed[node.uid]}")

    def _move(self, items: dict[str, str], folder: str) -> dict[str, str]:
        if not items:
            return {}
        target, failed = self._folder(folder), {}
        for uid, real in items.items():
            goal = f"{target}/{_split(real)[1]}"
            try:
                status = self._request("MOVE", real, {"Destination": f"http://{HOST}:{self._port}{quote(goal)}"})[0]
                if status == 403:
                    raise CloudError("am Ziel liegt schon etwas mit diesem Namen")
                self._expect("Verschieben", status, 201, 204)
            except AuthError:
                raise
            except CloudError as exc:
                failed[uid] = str(exc)
        for attempt in range(1, 4):
            try:
                arrived = {node.uid for node in self._list(target)}  # manche Fehler verschluckt die CLI
                break
            except CloudError as exc:
                if attempt == 3:
                    # Bestätigt hat die CLI es. Ein „gescheitert" ließe schon verschobene Fassungen aus der Versionsliste fallen.
                    log.warning("Das Verschieben ließ sich nicht nachprüfen: %s", exc)
                    return failed
                time.sleep(CHECK_SLEEP * attempt)
        return {uid: failed.get(uid, "nicht am Ziel angekommen") for uid in items if uid not in arrived}

    def trash(self, path: str) -> None:
        above, name = _split(path)
        node = _match(self._list(self._folder(above)), name)
        if not node:
            raise NotFoundError(f"In der Cloud nicht gefunden: {path}")
        self._delete(f"{self._folder(above)}/{node.name}")

    def trash_many(self, items: dict[str, str]) -> dict[str, str]:
        there, _, failed = self._unchanged(items)  # Fehlende sind schon weg, Ziel erreicht
        for uid, real in there.items():
            try:
                self._delete(real)
            except NotFoundError:
                pass
            except AuthError:
                raise
            except CloudError as exc:
                failed[uid] = str(exc)
        return failed

    def _delete(self, real: str) -> None:
        self._expect("Löschen", self._request("DELETE", real)[0], 200, 204)
        gone = real.lower()
        self._folders = {k: v for k, v in self._folders.items() if k != gone and not k.startswith(gone + "/")}

    def _unchanged(self, items: dict[str, str]) -> tuple[dict[str, str], set[str], dict[str, str]]:
        """Teilt {Kennung: Pfad}: noch dieselbe Fassung mit echtem Pfad, verschwunden, inzwischen ersetzt."""
        listed: dict[str, list[Node]] = {}
        there, missing, failed = {}, set(), {}
        for uid, path in items.items():
            above, name = _split(path)
            if above not in listed:
                try:
                    listed[above] = self._list(self._folder(above))
                except NotFoundError:
                    listed[above] = []
            node = _match(listed[above], name)
            if not node:
                missing.add(uid)
            elif node.uid != uid:
                failed[uid] = "in der Cloud inzwischen geändert, bleibt unverändert"
            else:
                there[uid] = f"{self._folder(above)}/{node.name}"
        return there, missing, failed


def _blocks(fh: BinaryIO, size: int) -> Iterator[bytes]:
    """Genau die angekündigte Menge. Was währenddessen dazukommt, gehört zur nächsten Fassung."""
    while size:
        block = fh.read(min(BLOCK, size))
        if not block:
            raise CloudError("Die Datei wurde während des Uploads kürzer")
        size -= len(block)
        yield block
