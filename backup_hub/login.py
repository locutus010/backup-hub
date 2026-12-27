"""Anmeldung bei den Anbietern und der Stand der Verbindung.

Proton nennt einen Link, den der Nutzer im Browser öffnet. Filen braucht E-Mail, Passwort und je nach Konto einen 2FA-Code.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from backup_hub import clis
from backup_hub.cloud import CLOUDS, CliMissing, CloudError
from backup_hub.filen import AUTH_FILE, data_dir
from backup_hub.proton import forget_login
from backup_hub.providers import open_client

TIMEOUT = 15 * 60
FILEN_TIMEOUT = 90
CHECK_EVERY = 300
EXPIRED = "Die Zeit für die Anmeldung ist abgelaufen. Starte sie noch einmal."
DRAFT = ".neu-"


def _is_proton(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "proton.me" or host.endswith(".proton.me"))


class _Login:
    """Eine Anmeldung zur Zeit, sie läuft im Hintergrund."""

    def __init__(self, on_connected: Callable[[], None] = lambda: None):
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._state = {"state": "idle", "url": None, "message": ""}
        self.on_connected = on_connected

    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set(self, process: subprocess.Popen | None, state: str, url: str | None = None,
             message: str = "") -> bool:
        with self._lock:
            if process is not self._process:
                return False  # inzwischen abgebrochen oder neu gestartet
            self._state = {"state": state, "url": url, "message": message}
            return True

    def _launch(self, cloud: str, arguments: list[str], **options) -> subprocess.Popen | None:
        """Unter gehaltenem Lock. None, wenn die CLI nicht startet; der Grund steht dann im Zustand."""
        try:
            self._process = subprocess.Popen([clis.binary(cloud), *arguments], stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, **options)
        except CloudError as exc:
            self._state = {"state": "failed", "url": None, "message": str(exc)}
            return None
        except OSError as exc:
            self._state = {"state": "failed", "url": None,
                           "message": f"{clis.name(cloud)} nicht ausführbar: {exc.strerror}"}
            return None
        self._state = {"state": "waiting", "url": None, "message": ""}
        return self._process

    def cancel(self) -> None:
        with self._lock:
            process, self._process = self._process, None
            self._state = {"state": "idle", "url": None, "message": ""}
        if process:
            process.terminate()

    def sign_out(self) -> None:
        """Löscht die gespeicherte Anmeldung. Eine gerade laufende endet vorher, sonst schriebe sie danach eine neue."""
        process = self._process
        self.cancel()
        if process:
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
        self._forget()

    def _forget(self) -> None:
        raise NotImplementedError


def _time_limit(process: subprocess.Popen, seconds: float) -> tuple[threading.Timer, threading.Event]:
    expired = threading.Event()

    def expire() -> None:
        expired.set()
        process.terminate()

    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    return timer, expired


class ProtonLogin(_Login):
    """Führt „auth login" aus. Der Link gehört nie ins Log: Wer ihn hat, könnte sich einmischen."""

    def start(self) -> None:
        with self._lock:
            if self._state["state"] == "waiting":
                return
            process = self._launch("proton", ["auth", "login"], stdin=subprocess.DEVNULL, text=True)
        if process:
            threading.Thread(target=self._follow, args=(process,), daemon=True).start()

    def _forget(self) -> None:
        forget_login()

    def _follow(self, process: subprocess.Popen) -> None:
        timer, expired = _time_limit(process, TIMEOUT)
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
            self._set(process, "failed", message=EXPIRED)
        elif foreign:
            self._set(process, "failed", message="Die Proton-CLI nannte einen unerwarteten Link. Aus Sicherheit "
                                                 "wird er nicht angezeigt.")
        elif code == 0:
            if self._set(process, "connected"):
                self.on_connected()
        else:
            self._set(process, "failed", message=f"Anmeldung gescheitert: {last or f'Exit-Code {code}'}")


class FilenLogin(_Login):
    """Lässt die CLI eine Anmeldedatei schreiben. Die Zugangsdaten gehen nur über die Umgebung des Prozesses an sie, und
    nichts von ihrer Ausgabe wird weitergegeben, denn darin steht die Mailadresse."""

    def __init__(self, on_connected: Callable[[], None] = lambda: None):
        super().__init__(on_connected)
        self._tidy()

    @staticmethod
    def _tidy() -> None:
        """Zwischenordner eines harten Abbruchs, darin kann noch das Passwort stehen."""
        folder = data_dir()
        for leftover in folder.glob(f"{DRAFT}*") if folder else ():
            try:
                if time.time() - leftover.stat().st_mtime > 2 * FILEN_TIMEOUT:
                    shutil.rmtree(leftover, ignore_errors=True)
            except OSError:
                pass

    def start(self, email: str, password: str, code: str = "") -> None:
        folder = data_dir()
        with self._lock:
            if self._state["state"] == "waiting":
                return
            if not folder:
                self._state = {"state": "failed", "url": None,
                               "message": "Melde dich mit dem Befehl „filen“ im Terminal an."}
                return
            try:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._tidy()
                draft = Path(tempfile.mkdtemp(dir=folder, prefix=DRAFT))
            except OSError as exc:
                self._state = {"state": "failed", "url": None, "message": f"{folder} ist nicht beschreibbar: {exc.strerror}"}
                return
            env = {k: v for k, v in os.environ.items() if not k.startswith("FILEN_")}
            env |= {"FILEN_CLI_DATA_DIR": str(draft), "FILEN_EMAIL": email, "FILEN_PASSWORD": password}
            if code:
                env["FILEN_2FA_CODE"] = code
            process = self._launch("filen", ["--skip-update", "export-auth-config"], stdin=subprocess.PIPE, cwd=draft,
                                   env=env)
        if process:
            threading.Thread(target=self._follow, args=(process, draft, folder, bool(code)), daemon=True).start()
        else:
            shutil.rmtree(draft, ignore_errors=True)

    def _forget(self) -> None:
        """Die CLI löscht diese Datei bei „filen logout" nicht. In Zwischenordnern kann sogar das Passwort stehen."""
        folder = data_dir()
        if not folder:
            raise CloudError("Diese Anmeldung gehört der Filen-CLI dieses Rechners. Melde dich im Terminal mit „filen logout“ ab.")
        try:
            (folder / AUTH_FILE).unlink(missing_ok=True)
            for leftover in folder.glob(f"{DRAFT}*"):
                shutil.rmtree(leftover, ignore_errors=True)
        except OSError as exc:
            raise CloudError(f"Die Anmeldung bei Filen ließ sich nicht löschen: {exc.strerror}")

    def _follow(self, process: subprocess.Popen, draft: Path, folder: Path, with_code: bool) -> None:
        timer, expired = _time_limit(process, FILEN_TIMEOUT)
        try:
            problem = self._converse(process, with_code)
            process.terminate()
            process.wait()
            timer.cancel()
            if problem is None:
                clean = draft / "ohne-passwort"
                clean.touch(mode=0o600)
                clean.write_bytes(_without_password((draft / AUTH_FILE).read_bytes()))
                with self._lock:
                    if process is not self._process:
                        return  # abgebrochen, die bisherige Anmeldung bleibt
                    os.replace(clean, folder / AUTH_FILE)
        except ValueError:
            problem = "Die Filen-CLI hat eine unerwartete Anmeldedatei geschrieben, sie wird nicht übernommen."
        except OSError as exc:
            problem = f"Die Anmeldung ließ sich nicht speichern: {exc.strerror}"
        finally:
            timer.cancel()
            process.stdout.close()
            shutil.rmtree(draft, ignore_errors=True)
        if problem is None:
            if self._set(process, "connected"):
                self.on_connected()
        else:
            self._set(process, "failed", message=EXPIRED if expired.is_set() else problem)

    @staticmethod
    def _converse(process: subprocess.Popen, with_code: bool) -> str | None:
        """Beantwortet die Rückfragen der CLI, jede erst, wenn sie erschienen ist. None = Anmeldedatei geschrieben."""
        said, answers = "", {"to proceed:": b"I am aware of the risks\n", "export location:": b"1\n"}
        while block := os.read(process.stdout.fileno(), 4096):
            said += block.decode(errors="replace")
            if "Saved auth config" in said:
                return None
            if "Invalid credentials!" in said:
                return "E-Mail oder Passwort stimmt nicht."
            if "2FA code" in said:  # so fragt sie auch nach einem falschen Code
                return "Der 2FA-Code stimmt nicht." if with_code else "Dein Konto braucht einen 2FA-Code."
            for question in [q for q in answers if q in said]:
                try:
                    process.stdin.write(answers.pop(question))
                    process.stdin.flush()
                except OSError:
                    pass  # sie ist schon zu Ende, der Exit-Code sagt mehr
        return f"Anmeldung bei Filen gescheitert (Exit-Code {process.wait()})."


def _without_password(data: bytes) -> bytes:
    """Die CLI legt auch Passwort und 2FA-Code ab. Gebraucht werden sie nur zum Anmelden, danach gilt der API-Schlüssel."""
    config = json.loads(base64.b64decode(data.strip(), validate=True))
    if not isinstance(config, dict) or not config.get("apiKey"):
        raise ValueError
    return base64.b64encode(json.dumps({k: v for k, v in config.items()
                                        if k not in ("password", "twoFactorCode")}).encode())


def all_logins() -> dict[str, ProtonLogin | FilenLogin]:
    return {"proton": ProtonLogin(), "filen": FilenLogin()}


class Connection:
    """Ist die Cloud verbunden? Geprüft wird im Hintergrund, damit die Oberfläche nie darauf wartet."""

    def __init__(self, cloud: str, clock: Callable[[], float] = time.monotonic):
        self._cloud, self._clock = cloud, clock
        self._lock = threading.Lock()
        self._checked: float | None = None
        self._busy = self._again = False
        self._state = {"connected": None, "message": ""}

    def state(self) -> dict:
        with self._lock:
            old = self._checked is None or self._clock() - self._checked > CHECK_EVERY
        if old:
            self.refresh()
        with self._lock:
            return dict(self._state)

    def restart(self) -> None:
        """Nach einer Anmeldung oder einem Wechsel der CLI: Das alte Ergebnis gilt nicht mehr."""
        with self._lock:
            self._state = {"connected": None, "message": ""}
        self.refresh()

    def refresh(self) -> None:
        with self._lock:
            if self._busy:
                self._again = True  # die laufende Prüfung begann vor dem Anlass für diese
                return
            self._busy = True
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self) -> None:
        name, again = CLOUDS[self._cloud].short, True
        while again:
            try:
                with open_client(self._cloud) as client:
                    connected = client.check_session()
                state = {"connected": connected, "message": "" if connected else f"{name} ist nicht verbunden."}
            except CliMissing as exc:
                state = {"connected": False, "message": str(exc)}
            except CloudError as exc:
                state = {"connected": None, "message": f"{name} nicht erreichbar: {exc}"}
            with self._lock:
                again, self._again = self._again, False
                self._state, self._checked, self._busy = state, self._clock(), again
