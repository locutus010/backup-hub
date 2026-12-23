"""HTTP-Server: Anmeldung prüfen, Anfragen verteilen, Antworten absichern."""
from __future__ import annotations

import json
import logging
import re
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qsl, unquote, urlsplit

from protonback.config import UnknownJob
from protonback.login import Connection, Login
from protonback.proton import AuthError, NotFoundError, ProtonError
from protonback.service import Busy, Service
from protonback.web import api
from protonback.web.api import ApiError, App, Request
from protonback.web.auth import Auth, Throttled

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

log = logging.getLogger("protonback.web")


def _pattern(path: str) -> re.Pattern[str]:
    return re.compile(path.replace("<id>", r"(?P<id>[\w-]{1,64})").replace("<n>", r"(?P<n>\d{1,15})"), re.ASCII)


def _static() -> dict[str, tuple[str, bytes]]:
    """Alle Dateien der Oberfläche. Ausgeliefert wird nur, was hier steht."""
    found = {}
    for item in (files("protonback.web") / "static").iterdir():
        suffix = item.name[item.name.rfind("."):]
        if suffix in TYPES:
            found["/" + item.name] = (TYPES[suffix], item.read_bytes())
    found["/"] = found.pop("/index.html")
    return found


def create_server(host: str, port: int, service: Service, auth: Auth, login: Login) -> ThreadingHTTPServer:
    connection = Connection()
    login.on_connected = connection.refresh
    app = App(service, auth, login, connection)
    static = _static()
    routes = [(r.method, _pattern(r.path), r) for r in api.ROUTES]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version, sys_version = "protonback", ""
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
                extra = {} if request.new_token is None else {"Set-Cookie": api.cookie(request.new_token)}
                self._json(200, answer, extra)
            except ApiError as exc:
                self._error(exc.status, str(exc), exc.headers)
            except Throttled as exc:
                self._error(429, str(exc), {"Retry-After": str(exc.seconds)})
            except UnknownJob:
                self._error(404, "Diesen Job gibt es nicht.")
            except Busy as exc:
                self._error(409, str(exc))
            except AuthError:
                self._error(409, "Proton ist nicht verbunden.")
            except NotFoundError:
                self._error(404, "In der Cloud nicht gefunden.")
            except ProtonError as exc:
                self._error(502, f"Proton antwortet nicht wie erwartet: {exc}")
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
                morsel = SimpleCookie(self.headers.get("Cookie", "")).get("pb_session")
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

        def _send(self, status: int, data: bytes, kind: str, headers: dict[str, str]) -> None:
            self.send_response(status)
            for name, value in ({"Content-Type": kind, "Content-Length": str(len(data))} | SECURITY | headers).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

    return ThreadingHTTPServer((host, port), Handler)
