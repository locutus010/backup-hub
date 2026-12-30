"""Was alle Cloud-Anbieter gemeinsam können. Der Kern kennt nur dieses Modul, nie einen bestimmten Anbieter."""
from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


class CloudError(Exception):
    pass


class AuthError(CloudError):
    pass


class NotFoundError(CloudError):
    pass


class UnsupportedNameError(CloudError):
    pass


class CliMissing(CloudError):
    """Die CLI des Anbieters ist noch nicht geladen."""


class TargetProblem(CloudError):
    """Am Ziel stimmt etwas nicht, das ein neuer Versuch nicht behebt, etwa eine volle Platte."""


class TargetMissing(TargetProblem):
    """Die Platte ist nicht angeschlossen."""


class Cancelled(Exception):
    """Hält einen Lauf vor dem nächsten Schritt an."""


@dataclass(frozen=True)
class CloudInfo:
    id: str
    label: str
    root: str  # darunter liegen alle Pfade
    backups: str  # Vorgabe für die Ordner der Backups
    archive: str  # Vorgabe für frühere Fassungen geänderter Dateien
    deleted: str  # Vorgabe für Gelöschtes
    folds_case: bool  # gelten „Foto.jpg“ und „foto.jpg“ als derselbe Name?
    checksums: bool
    local: bool = False  # eine Platte am NAS: ohne Anmeldung, CLI und Papierkorb
    photos: bool = False  # gibt es eine Foto-Zeitleiste, die sich laden lässt?

    @property
    def short(self) -> str:
        """Für Sätze: „Proton ist nicht verbunden.“"""
        return self.label.split()[0]

    def fold(self, name: str) -> str:
        """Gleich für alle Schreibweisen, die der Anbieter nicht unterscheidet."""
        return name.lower() if self.folds_case else name


CLOUDS = {info.id: info for info in (
    CloudInfo("proton", "Proton Drive", "/my-files", "/my-files/backup/nas", "/my-files/backup/alte-versionen",
              "/my-files/backup/geloeschte-versionen", folds_case=False, checksums=True, photos=True),
    CloudInfo("filen", "Filen", "", "/backup/nas", "/backup/alte-versionen", "/backup/geloeschte-versionen",
              folds_case=True, checksums=False),
    # Ob Groß- und Kleinschreibung zählt, hängt vom Dateisystem ab. Der Client sieht nach, geprüft wird vorsichtig.
    CloudInfo("disk", "Festplatte", "", "/backup-hub/aktuell", "/backup-hub/alte-versionen",
              "/backup-hub/geloeschte-versionen", folds_case=True, checksums=False, local=True),
)}
ONLINE = {name: info for name, info in CLOUDS.items() if not info.local}


@dataclass(frozen=True)
class Node:
    """Ein Eintrag in einem Cloud-Ordner."""

    name: str | None  # None = in der Cloud nicht entschlüsselbar
    kind: str  # "folder", "file" oder "other" (etwa Proton Docs, nicht ladbar)
    uid: str = ""
    size: int = 0
    mtime: float = 0.0
    sha1: str = ""  # "" wenn die Cloud keine Prüfsumme kennt
    mark: str = ""  # ändert sich mit dem Inhalt


@dataclass(frozen=True)
class Photo:
    """Ein Foto oder Video aus der Zeitleiste."""

    uid: str
    name: str
    size: int
    sha1: str  # "" wenn die Cloud keine Prüfsumme kennt
    taken: float
    related: tuple[str, ...] = ()  # Kennungen, die nicht selbst in der Zeitleiste stehen, etwa das Video eines Live-Photos


class Access(ABC):
    """Zugang zu einem Anbieter."""

    info: CloudInfo

    def __init__(self, cancel: threading.Event | None = None):
        self._cancel = cancel

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        """Gibt frei, was der Client offen hält."""

    def check_cancelled(self) -> None:
        if self._cancel and self._cancel.is_set():
            raise Cancelled

    def pause(self, seconds: float) -> None:
        """Wartet, lässt sich dabei aber anhalten."""
        if self._cancel:
            self._cancel.wait(seconds)
        else:
            time.sleep(seconds)
        self.check_cancelled()

    @abstractmethod
    def check_session(self) -> bool: ...


class Photos(Access):
    """Die Fotos eines Kontos. Kann nur lesen, und das soll so bleiben."""

    @abstractmethod
    def timeline(self) -> list[Photo]: ...

    @abstractmethod
    def photo(self, uid: str) -> Photo: ...

    @abstractmethod
    def fetch(self, group: list[Photo], folder: Path) -> dict[str, Path]:
        """Lädt in einen leeren Ordner, liefert {Kennung: Datei}. Was fehlt, kam nicht an. Der Aufrufer prüft den Inhalt."""


class Cloud(Access):
    def nodes(self, path: str) -> list[Node]:
        """Vollständiger Inhalt eines Ordners. Lässt sich auch während langer Auflistungen anhalten."""
        self.check_cancelled()
        return self._nodes(path)

    @abstractmethod
    def _nodes(self, path: str) -> list[Node]: ...

    @abstractmethod
    def exists(self, path: str) -> bool: ...

    @abstractmethod
    def ensure_folder(self, path: str) -> None: ...

    @abstractmethod
    def upload(self, local: Path, folder: str) -> None: ...

    @abstractmethod
    def upload_many(self, paths: list[Path], folder: str) -> dict[str, str]:
        """Lädt Dateien eines Ordners hoch und liefert {Dateiname: Grund} der gescheiterten."""

    @abstractmethod
    def uploaded_mark(self, path: str, size: int, sha1: str) -> str:
        """Node.mark der Datei, die dieser Client gerade hochgeladen hat."""

    @abstractmethod
    def download_many(self, paths: list[str], folder: Path) -> None:
        """Lädt Dateien unter ihrem Cloud-Namen in einen leeren Ordner. Der Aufrufer prüft den Inhalt."""

    @abstractmethod
    def archive_many(self, items: dict[str, str], folder: str) -> dict[str, str]:
        """Bringt {Kennung: Pfad} vor dem Überschreiben in Sicherheit; liefert {Kennung: Grund} der gescheiterten."""

    @abstractmethod
    def move(self, path: str, folder: str) -> None: ...

    @abstractmethod
    def trash(self, path: str) -> None: ...

    @abstractmethod
    def trash_many(self, items: dict[str, str]) -> dict[str, str]:
        """{Kennung: Pfad} in den Papierkorb; liefert {Kennung: Grund} der gescheiterten."""

    def inventory(self, path: str) -> dict[str, int] | None:
        """Was wirklich da ist, {Pfad: Größe}. None, wenn das Nachsehen zu lange dauert und der Index gelten muss."""
        return None

    def room(self) -> int | None:
        """Freier Platz in Byte, None wenn unbekannt."""
        return None

    def name_problem(self, local: Path) -> str | None:
        """Warum sich eine Datei unter diesem Namen nicht hochladen lässt."""
        return None
