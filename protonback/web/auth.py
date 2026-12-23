"""Ein Passwort, Sitzungen und eine wachsende Wartezeit nach Fehlversuchen."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Callable

MIN_LENGTH = 10
SESSION_SECONDS = 30 * 86400
FREE_TRIES = 5
MAX_WAIT = 300
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # ohne leicht verwechselbare Zeichen


class Throttled(Exception):
    def __init__(self, seconds: int):
        super().__init__(f"Zu viele Versuche. Warte {seconds} Sekunden.")
        self.seconds = seconds


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024).hex()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self._code = "".join(secrets.choice(CODE_LETTERS) for _ in range(8))
        self._failures, self._blocked_until = 0, 0.0

    # Die Datei wird jedes Mal gelesen: „protonback password" ändert sie neben dem laufenden Dienst.
    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_name(self.path.name + ".tmp")
        with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            json.dump(data, fh)
        os.replace(draft, self.path)

    @property
    def ready(self) -> bool:
        return "hash" in self._read()

    def setup_code(self) -> str:
        return f"{self._code[:4]}-{self._code[4:]}"

    def _check_wait(self) -> None:
        left = self._blocked_until - self.clock()
        if left > 0:
            raise Throttled(math.ceil(left))

    def _count(self, success: bool) -> None:
        self._failures = 0 if success else self._failures + 1
        if self._failures >= FREE_TRIES:
            self._blocked_until = self.clock() + min(MAX_WAIT, 2 ** min(self._failures - FREE_TRIES, 20))

    def set_up(self, code: str, password: str) -> None:
        with self._lock:
            if self.ready:
                raise ValueError("Ein Passwort ist schon festgelegt.")
            self._check_wait()
            given = code.strip().upper().replace("-", "")
            right = hmac.compare_digest(given.encode(), self._code.encode())
            self._count(right)
            if not right:
                raise ValueError("Der Code stimmt nicht. Er steht im Log des Containers.")
            self._store(password)

    def change(self, password: str) -> None:
        """Setzt ein neues Passwort und beendet alle Sitzungen."""
        with self._lock:
            self._store(password)

    def _store(self, password: str) -> None:
        if len(password) < MIN_LENGTH:
            raise ValueError(f"Das Passwort braucht mindestens {MIN_LENGTH} Zeichen.")
        salt = secrets.token_bytes(16)
        self._write({"salt": salt.hex(), "hash": _hash(password, salt), "sessions": {}})

    def login(self, password: str) -> str | None:
        """Liefert einen Sitzungsschlüssel oder None bei falschem Passwort."""
        with self._lock:
            self._check_wait()
            data = self._read()
            right = "hash" in data and hmac.compare_digest(_hash(password, bytes.fromhex(data["salt"])), data["hash"])
            self._count(right)
            if not right:
                return None
            token, now = secrets.token_urlsafe(32), self.clock()
            sessions = {k: end for k, end in data["sessions"].items() if end > now}
            self._write(data | {"sessions": sessions | {_digest(token): now + SESSION_SECONDS}})
            return token

    def valid(self, token: str) -> bool:
        return self._read().get("sessions", {}).get(_digest(token), 0) > self.clock()

    def logout(self, token: str) -> None:
        with self._lock:
            data = self._read()
            if data.get("sessions", {}).pop(_digest(token), None):
                self._write(data)
