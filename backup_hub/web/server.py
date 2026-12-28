"""HTTP-Server: Anmeldung prüfen, Anfragen verteilen, Antworten absichern."""
from __future__ import annotations

import json
import logging
import re
import shutil
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from backup_hub.browse import Missing, NoSpace
from backup_hub.clis import Installer
from backup_hub.cloud import ONLINE, CloudError, NotFoundError, TargetProblem
from backup_hub.config import UnknownJob
from backup_hub.login import Connection, FilenLogin, ProtonLogin
from backup_hub.service import Busy, Service
from backup_hub.web import api
from backup_hub.web.api import ApiError, App, Request
from backup_hub.web.auth import Auth, Throttled

MAX_BODY = 64 * 1024
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml",
         ".txt": "text/plain; charset=utf-8"}
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                               "img-src 'self' data:; connect-src 'self'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

log = logging.getLogger("backup_hub.web")


def _pattern(path: str) -> re.Pattern[str]:
    path = path.replace("<cloud>", f"(?P<cloud>{'|'.join(ONLINE)})")
    return re.compile(path.replace("<id>", r"(?P<id>[\w-]{1,64})").replace("<n>", r"(?P<n>\d{1,15})"), re.ASCII)


def _static() -> dict[str, tuple[str, bytes]]:
    """Alle Dateien der Oberfläche. Ausgeliefert wird nur, was hier steht."""
    found = {}
    for item in (files("backup_hub.web") / "static").iterdir():
        suffix = item.name[item.name.rfind("."):]
        if suffix in TYPES:
            found["/" + item.name] = (TYPES[suffix], item.read_bytes())
    found["/"] = found.pop("/index.html")
    return found


def create_server(host: str, port: int, service: Service, auth: Auth,
                  logins: dict[str, ProtonLogin | FilenLogin]) -> ThreadingHTTPServer:
    connections = {cloud: Connection(cloud) for cloud in logins}
    for cloud, login in logins.items():
        login.on_connected = connections[cloud].restart
    installers = {cloud: Installer(cloud, connections[cloud].restart) for cloud in logins}
    app = App(service, auth, logins, connections, installers)
    static = _static()
    shutil.rmtree(api.downloads_folder(), ignore_errors=True)  # Reste eines harten Abbruchs
    api.downloads_folder().mkdir(parents=True)
    routes = [(r.method, _pattern(r.path), r) for r in api.ROUTES]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version, sys_version = "backup-hub", ""
        timeout = 30

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

        def do_DELETE(self) -> None:
            self._handle("DELETE")

        def log_message(self, *args) -> None:
            pass  # Anfragen gehören nicht ins Log

        def _handle(self, method: str) -> None:
            url = urlsplit(self.path)
            try:
                if method == "GET" and url.path in static:
                    kind, data = static[url.path]
                    return self._send(200, data, kind, {"Cache-Control": "no-cache"})
                request, answer = self._call(method, unquote(url.path), url.query)
                if isinstance(answer, api.Download):
                    return self._file(answer.path)
                extra = {} if request.new_token is None else {"Set-Cookie": api.cookie(request.new_token)}
                self._json(200, answer, extra)
            except ApiError as exc:
                self._error(exc.status, str(exc), exc.headers)
            except Throttled as exc:
                self._error(429, str(exc), {"Retry-After": str(exc.seconds)})
            except UnknownJob:
                self._error(404, "Diesen Job gibt es nicht.")
            except (Busy, TargetProblem) as exc:
                self._error(409, str(exc))
            except Missing as exc:
                self._error(404, str(exc))
            except NotFoundError:
                self._error(404, "Am Ziel nicht gefunden.")
            except CloudError as exc:
                self._error(502, str(exc))
            except NoSpace as exc:
                self._error(507, str(exc))
            except ValueError as exc:
                self._error(400, str(exc))
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except Exception:
                log.exception("Unerwarteter Fehler bei %s %s", method, url.path)
                self._error(500, "Unerwarteter Fehler. Einzelheiten stehen im Log des Containers.")

        def _call(self, method: str, path: str, query: str) -> tuple[Request, object]:
            found = next(((r, m) for verb, pattern, r in routes if verb == method and (m := pattern.fullmatch(path))),
                         None)
            token = self._token()
            if found is None:
                raise ApiError(404, "Diese Adresse gibt es nicht.")
            route, match = found
            if not route.public and not app.auth.valid(token):
                raise ApiError(401, "Bitte melde dich an.")
            body = {} if method == "GET" else self._body()
            request = Request(app, match.groupdict(), dict(parse_qsl(query)), body, token)
            return request, route.run(request)

        def _token(self) -> str:
            try:
                morsel = SimpleCookie(self.headers.get("Cookie", "")).get("bh_session")
            except CookieError:
                return ""
            return morsel.value if morsel else ""

        def _body(self) -> dict:
            origin = urlsplit(self.headers.get("Origin") or "")
            if origin.scheme not in ("http", "https") or origin.netloc.lower() != self.headers.get("Host", "").lower():
                raise ApiError(403, "Anfrage von einer fremden Seite abgelehnt.")
            if self.headers.get_content_type() != "application/json" or "Content-Type" not in self.headers:
                raise ApiError(400, "Erwartet wird JSON.")
            length = self.headers.get("Content-Length", "")
            if not length.isdigit():
                raise ApiError(400, "Länge der Anfrage fehlt.")
            if int(length) > MAX_BODY:
                raise ApiError(413, "Die Anfrage ist zu groß.")
            try:
                body = json.loads(self.rfile.read(int(length)))
            except ValueError:
                raise ApiError(400, "Ungültiges JSON.")
            if not isinstance(body, dict):
                raise ApiError(400, "Erwartet wird ein JSON-Objekt.")
            return body

        def _json(self, status: int, answer: object, headers: dict[str, str]) -> None:
            self._send(status, json.dumps(answer).encode(), "application/json", {"Cache-Control": "no-store"} | headers)

        def _error(self, status: int, message: str, headers: dict[str, str] | None = None) -> None:
            # Ein womöglich ungelesener Rest der Anfrage würde sonst als nächste Anfrage gelten.
            self.close_connection = True
            self._json(status, {"error": message}, {"Connection": "close"} | (headers or {}))

        def _file(self, path: Path) -> None:
            try:
                with path.open("rb") as fh:
                    # Immer als Download: Fremde Inhalte dürfen nie als Seite dieser Oberfläche gelten.
                    self._head(200, path.stat().st_size, "application/octet-stream", {
                        "Cache-Control": "no-store",
                        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.name, safe='')}"})
                    shutil.copyfileobj(fh, self.wfile)
            except OSError:
                self.close_connection = True  # der Kopf ist schon gesendet, der Browser meldet den Abbruch
            finally:
                shutil.rmtree(path.parent, ignore_errors=True)

        def _send(self, status: int, data: bytes, kind: str, headers: dict[str, str]) -> None:
            self._head(status, len(data), kind, headers)
            self.wfile.write(data)

        def _head(self, status: int, length: int, kind: str, headers: dict[str, str]) -> None:
            self.send_response(status)
            for name, value in ({"Content-Type": kind, "Content-Length": str(length)} | SECURITY | headers).items():
                self.send_header(name, value)
            self.end_headers()

    return ThreadingHTTPServer((host, port), Handler)
