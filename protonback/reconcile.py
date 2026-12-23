from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Action(Enum):
    UPLOAD = "hochladen"
    DOWNLOAD = "herunterladen"
    TRASH_REMOTE = "in der Cloud löschen"
    TRASH_LOCAL = "auf dem NAS löschen"
    CONFLICT = "Konflikt, beide behalten"
    RECORD = "gleich, nur merken"
    FORGET = "auf beiden Seiten gelöscht"


@dataclass(frozen=True)
class Base:
    sha1: str
    remote_mark: str


def decide(local: str | None, remote: str | None, remote_mark: str | None, base: Base | None) -> Action | None:
    """local/remote: SHA1 oder None, wenn die Datei dort fehlt. remote ist "" bei unbekannter Prüfsumme."""
    if base is None:
        local_changed, remote_changed = local is not None, remote_mark is not None
    else:
        local_changed, remote_changed = local != base.sha1, remote_mark != base.remote_mark
    if not local_changed and not remote_changed:
        return None
    if local is None and remote_mark is None:
        return Action.FORGET
    if local_changed and remote_changed:
        if local is None:
            return Action.DOWNLOAD
        if remote_mark is None:
            return Action.UPLOAD
        return Action.RECORD if local == remote else Action.CONFLICT
    if local_changed:
        return Action.TRASH_REMOTE if local is None else Action.UPLOAD
    return Action.TRASH_LOCAL if remote_mark is None else Action.DOWNLOAD
