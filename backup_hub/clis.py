"""Findet, lädt und wechselt die CLIs der Anbieter. Sie liegen bei den dauerhaften Daten, nicht im Image."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from backup_hub import config
from backup_hub.cloud import CLOUDS, CliMissing, CloudError

log = logging.getLogger("backup_hub.clis")

MAX_BYTES = 400 * 1024 * 1024
IDLE_TIMEOUT = 60
PROBE_TIMEOUT = 60
SCHEMES = ("https",)
VERSION = re.compile(r"\d{1,6}(\.\d{1,6}){1,3}", re.ASCII)
LATEST = {"proton": "https://proton.me/download/drive/cli/version.json",
          "filen": "https://api.github.com/repos/FilenCloudDienste/filen-cli/releases/latest"}


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    algorithm: str  # "sha512" oder "sha256"
    digest: str


@dataclass(frozen=True)
class _Cli:
    name: str
    env: str
    home: str  # wo die übliche Installation auf einem Rechner liegt
    probe: tuple[str, ...]  # läuft ohne Anmeldung und ändert nichts


CLIS = {"proton": _Cli("proton-drive", "PROTON_DRIVE_CLI", ".local/bin/proton-drive", ("version",)),
        "filen": _Cli("filen", "FILEN_CLI", ".filen-cli/bin/filen", ("--skip-update", "--help"))}

# Mit diesen Versionen ist Backup Hub getestet. Die Prüfsummen stammen von den Anbietern (Stand 2026-12-25).
_PROTON = "https://proton.me/download/drive/cli/0.9.0/linux-{}/proton-drive"
_FILEN = "https://github.com/FilenCloudDienste/filen-cli/releases/download/v0.0.36/filen-cli-v0.0.36-linux-{}"
TESTED = {
    ("proton", "x64"): Release("0.9.0", _PROTON.format("x64"), "sha512",
                               "3533025ba69ae112b64e3e01fbcc1ad0688136a4043f6cf6a72886967d85fdcd"
                               "9ec235479c2e113171614be5225bfba93427509a05ca5aa6071d924fa7e91ca8"),
    ("proton", "arm64"): Release("0.9.0", _PROTON.format("arm64"), "sha512",
                                 "c8d5a6b174e57f06d05cb5483400b9963faf58e743b6b33706bb73ecff718047"
                                 "ffce6b439994255b94b5b226b90d2e91bef7418ec96c1c3f5d8bf39b6cd01321"),
    ("filen", "x64"): Release("0.0.36", _FILEN.format("x64"), "sha256",
                              "be690d94d3310187dc7b4fe46b3e49becfb327c29ac64d49cfe73252c7c3c04a"),
    ("filen", "arm64"): Release("0.0.36", _FILEN.format("arm64"), "sha256",
                                "fda28526b5d11f9e860eb1bce8a8069da30fe03ccb5b58d6558e0c24845cbca4"),
}
_locks = {cloud: threading.Lock() for cloud in CLIS}


# --- Finden

def _folder(cloud: str) -> Path:
    return config.config_dir() / "cli" / cloud


def _find(cloud: str) -> tuple[str, str | None]:
    """Herkunft und Pfad."""
    cli = CLIS[cloud]
    if os.environ.get(cli.env):
        return "system", os.environ[cli.env]
    managed = _folder(cloud) / "aktiv" / cli.name
    if managed.is_file():
        return "managed", str(managed)
    home = Path.home() / cli.home
    found = shutil.which(cli.name) or (str(home) if os.access(home, os.X_OK) else None)
    return ("system", found) if found else ("none", None)


def binary(cloud: str) -> str:
    path = _find(cloud)[1]
    if not path:
        raise CliMissing(f"Die {name(cloud)} ist noch nicht geladen. Das geht in den Einstellungen.")
    return path


def name(cloud: str) -> str:
    return f"{CLOUDS[cloud].short}-CLI"


def state(cloud: str) -> dict:
    source = _find(cloud)[0]
    active = _active(cloud) if source == "managed" else None
    return {"source": source, "version": active, "previous": _previous(cloud) if active else None,
            "tested": next(r.version for (c, _), r in TESTED.items() if c == cloud)}


def _active(cloud: str) -> str | None:
    try:
        return os.readlink(_folder(cloud) / "aktiv")
    except OSError:
        return None


def _versions(cloud: str) -> list[str]:
    folder = _folder(cloud)
    return [p.name for p in folder.iterdir() if VERSION.fullmatch(p.name)] if folder.is_dir() else []


def _previous(cloud: str) -> str | None:
    return next((v for v in _versions(cloud) if v != _active(cloud)), None)


# --- Angebote

def _processor() -> str:
    machine = platform.machine()
    try:
        return {"x86_64": "x64", "aarch64": "arm64"}[machine]
    except KeyError:
        raise CloudError(f"Für diesen Prozessor gibt es keine CLI: {machine}")


def tested(cloud: str) -> Release:
    return TESTED[cloud, _processor()]


def latest(cloud: str) -> Release:
    """Neueste Version laut Anbieter. Auch die Prüfsumme kommt von dort, sie erkennt also nur Übertragungsfehler."""
    processor = _processor()
    try:
        with _open(LATEST[cloud]) as answer:
            data = json.loads(answer.read(4 * 1024 * 1024))
        found = _latest_proton(data, processor) if cloud == "proton" else _latest_filen(data, processor)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration) as exc:
        raise CloudError(f"Die neueste Version der {name(cloud)} ließ sich nicht abfragen: {exc or 'keine passende Datei'}")
    _check_version(found.version)
    return found


def _latest_proton(data: dict, processor: str) -> Release:
    stable = [r for r in data["Releases"] if r["CategoryName"] == "Stable" and VERSION.fullmatch(r["Version"])]
    newest = max(stable, key=lambda r: [int(n) for n in r["Version"].split(".")])
    file = next(f for f in newest["Files"] if f["Platform"] == f"linux/{processor}")
    return Release(newest["Version"], file["Url"], "sha512", file["Sha512CheckSum"].lower())


def _latest_filen(data: dict, processor: str) -> Release:
    tag = data["tag_name"]
    file = next(a for a in data["assets"] if a["name"] == f"filen-cli-{tag}-linux-{processor}")
    algorithm, _, digest = file["digest"].partition(":")
    if algorithm != "sha256":
        raise ValueError("unbekannte Prüfsumme")
    return Release(tag.removeprefix("v"), file["browser_download_url"], algorithm, digest.lower())


# --- Laden und Umschalten

def install(cloud: str, release: Release) -> None:
    """Schaltet erst um, wenn die neue CLI geprüft ist und startet. Die bisherige bleibt als vorige Version liegen."""
    _check_version(release.version)
    with _exclusive(cloud):
        folder, before = _folder(cloud), _active(cloud)
        folder.mkdir(parents=True, exist_ok=True)
        for leftover in folder.glob(".neu-*"):  # von einem harten Abbruch
            shutil.rmtree(leftover, ignore_errors=True)
        with tempfile.TemporaryDirectory(dir=folder, prefix=".neu-") as tmp:
            draft = Path(tmp) / CLIS[cloud].name
            try:
                _download(release, draft)
                draft.chmod(0o755)
                _probe(cloud, draft)
                target = folder / release.version
                target.mkdir(exist_ok=True)
                os.replace(draft, target / draft.name)
                _activate(cloud, release.version)
            except OSError as exc:
                raise CloudError(f"Die {name(cloud)} ließ sich nicht laden: {getattr(exc, 'reason', None) or exc}")
        keep = {release.version, before if before != release.version else _previous(cloud)}
        for version in _versions(cloud):
            if version not in keep:
                shutil.rmtree(folder / version, ignore_errors=True)


def rollback(cloud: str) -> None:
    with _exclusive(cloud):
        previous = _previous(cloud)
        if not previous:
            raise CloudError(f"Es gibt keine vorige Version der {name(cloud)}.")
        _activate(cloud, previous)


class Installer:
    """Lädt eine CLI im Hintergrund, damit die Oberfläche nicht darauf wartet."""

    def __init__(self, cloud: str, on_done: Callable[[], None] = lambda: None):
        self.cloud, self.on_done = cloud, on_done
        self._lock = threading.Lock()
        self._state = {"state": "idle", "message": ""}

    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def start(self, release: Release) -> bool:
        """False, wenn gerade schon geladen wird."""
        with self._lock:
            if self._state["state"] == "loading":
                return False
            self._state = {"state": "loading", "message": ""}
        threading.Thread(target=self._run, args=(release,), daemon=True).start()
        return True

    def _run(self, release: Release) -> None:
        try:
            install(self.cloud, release)
            state = {"state": "idle", "message": ""}
        except CloudError as exc:
            state = {"state": "failed", "message": str(exc)}
        except Exception as exc:
            log.exception("Unerwarteter Fehler beim Laden der %s", name(self.cloud))
            state = {"state": "failed", "message": f"Unerwarteter Fehler: {type(exc).__name__}"}
        with self._lock:
            self._state = state
        if state["state"] == "idle":
            self.on_done()


class _exclusive:
    def __init__(self, cloud: str):
        self.cloud = cloud

    def __enter__(self) -> None:
        if not _locks[self.cloud].acquire(blocking=False):
            raise CloudError(f"Die {name(self.cloud)} wird gerade schon geladen.")

    def __exit__(self, *exc) -> None:
        _locks[self.cloud].release()


def _check_version(version: str) -> None:
    if not VERSION.fullmatch(version):
        raise CloudError(f"Ungültige Version: {version[:40]!r}")  # sie wird zum Ordnernamen


def _activate(cloud: str, version: str) -> None:
    link = _folder(cloud) / ".neu-aktiv"
    link.unlink(missing_ok=True)
    link.symlink_to(version)
    os.replace(link, link.with_name("aktiv"))


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url: str) -> None:
    if urlsplit(url).scheme not in SCHEMES:
        raise CloudError("Der Anbieter nennt eine Adresse ohne https, sie wird nicht geladen.")


def _open(url: str):
    _check_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "backup-hub"})
    return urllib.request.build_opener(_Redirects).open(request, timeout=IDLE_TIMEOUT)


def _download(release: Release, target: Path) -> None:
    digest, size = hashlib.new(release.algorithm), 0
    with _open(release.url) as answer, target.open("wb") as out:
        while chunk := answer.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise CloudError("Die Datei des Anbieters ist unerwartet groß.")
            digest.update(chunk)
            out.write(chunk)
    if not hmac.compare_digest(digest.hexdigest(), release.digest):
        raise CloudError("Die geladene Datei ist beschädigt oder verändert, ihre Prüfsumme stimmt nicht.")


def _probe(cloud: str, path: Path) -> None:
    try:
        done = subprocess.run([str(path), *CLIS[cloud].probe], stdin=subprocess.DEVNULL, capture_output=True,
                              cwd=path.parent, timeout=PROBE_TIMEOUT)
    except PermissionError:
        raise CloudError("Der Config-Ordner erlaubt keine Programme. Binde ihn ohne „noexec“ ein.")
    except subprocess.TimeoutExpired:
        raise CloudError(f"Die {name(cloud)} antwortet beim Probestart nicht.")
    if done.returncode:
        hint = " Dein Prozessor braucht AVX2." if done.returncode < 0 else ""
        raise CloudError(f"Die {name(cloud)} startet hier nicht (Exit-Code {done.returncode}).{hint}")
