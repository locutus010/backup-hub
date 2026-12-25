"""Wählt zum Anbieter eines Jobs den passenden Client."""
from __future__ import annotations

import threading

from backup_hub.cloud import CliMissing, Cloud
from backup_hub.proton import ProtonClient


def open_client(cloud: str, cancel: threading.Event | None = None) -> Cloud:
    """Mit „with" benutzen, manche Clients halten einen Prozess offen."""
    if cloud == "proton":
        return ProtonClient(cancel=cancel)
    raise CliMissing("Filen ist noch nicht angebunden.")
