"""Anmeldung bei Proton über den Link, den die CLI ausgibt, und der Stand der Verbindung."""
from __future__ import annotations

import re
import subprocess
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from backup_hub import clis
from backup_hub.cloud import CloudError
from backup_hub.proton import ProtonClient

TIMEOUT = 15 * 60
CHECK_EVERY = 300


def _is_proton(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "proton.me" or host.endswith(".proton.me"))


class Login:
    """Führt „auth login" aus. Der Link gehört nie ins Log: Wer ihn hat, könnte sich einmischen."""

    def __init__(self, on_connected: Callable[[], None] = lambda: None):
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._state = {"state": "idle", "url": None, "message": ""}
        self.on_connected = on_connected

    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set(self, process: subprocess.Popen[str] | None, state: str, url: str | None = None,
             message: str = "") -> bool:
        with self._lock:
            if process is not self._process:
                return False  # inzwischen abgebrochen oder neu gestartet
            self._state = {"state": state, "url": url, "message": message}
            return True

    def start(self) -> None:
        with self._lock:
            if self._state["state"] == "waiting":
                return
            try:
                self._process = subprocess.Popen([clis.binary("proton"), "auth", "login"], stdin=subprocess.DEVNULL,
                                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            except CloudError as exc:
                self._state = {"state": "failed", "url": None, "message": str(exc)}
                return
            except OSError as exc:
                self._state = {"state": "failed", "url": None, "message": f"Proton-CLI nicht ausführbar: {exc}"}
                return
            self._state = {"state": "waiting", "url": None, "message": ""}
            process = self._process
        threading.Thread(target=self._follow, args=(process,), daemon=True).start()

    def cancel(self) -> None:
        with self._lock:
            process, self._process = self._process, None
            self._state = {"state": "idle", "url": None, "message": ""}
        if process:
            process.terminate()

    def _follow(self, process: subprocess.Popen[str]) -> None:
        expired = threading.Event()

        def expire() -> None:
            expired.set()
            process.terminate()

        timer = threading.Timer(TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        last, foreign = "", False
        for line in process.stdout:
            found = re.search(r"https?://\S+", line)
            if not found:
                last = line.strip() or last
            elif _is_proton(found[0]):
                self._set(process, "waiting", found[0])
            else:
                foreign = True
                process.terminate()
        code = process.wait()
        timer.cancel()
        if expired.is_set():
            self._set(process, "failed", message="Die Zeit für die Anmeldung ist abgelaufen. Starte sie noch einmal.")
        elif foreign:
            self._set(process, "failed", message="Die Proton-CLI nannte einen unerwarteten Link. Aus Sicherheit "
                                                 "wird er nicht angezeigt.")
        elif code == 0:
            if self._set(process, "connected"):
                self.on_connected()
        else:
            self._set(process, "failed", message=f"Anmeldung gescheitert: {last or f'Exit-Code {code}'}")


class Connection:
    """Ist Proton verbunden? Geprüft wird im Hintergrund, damit die Oberfläche nie darauf wartet."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._checked: float | None = None
        self._busy = False
        self._state = {"connected": None, "message": ""}

    def state(self) -> dict:
        with self._lock:
            old = self._checked is None or self._clock() - self._checked > CHECK_EVERY
        if old:
            self.refresh()
        with self._lock:
            return dict(self._state)

    def refresh(self) -> None:
        with self._lock:
            if self._busy:
                return
            self._busy = True
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self) -> None:
        try:
            connected = ProtonClient().check_session()
            state = {"connected": connected, "message": "" if connected else "Proton ist nicht verbunden."}
        except CloudError as exc:
            state = {"connected": None, "message": f"Proton nicht erreichbar: {exc}"}
        with self._lock:
            self._state, self._checked, self._busy = state, self._clock(), False
