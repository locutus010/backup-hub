"""Wählt zum Anbieter eines Jobs den passenden Client."""
from __future__ import annotations

import threading

from backup_hub.cloud import Access, Cloud
from backup_hub.config import Job, PhotoJob
from backup_hub.disks import DiskClient
from backup_hub.filen import FilenClient
from backup_hub.proton import ProtonClient, ProtonPhotos


def open_client(cloud: str, cancel: threading.Event | None = None) -> Cloud:
    """Mit „with" benutzen, manche Clients halten einen Prozess offen."""
    return FilenClient(cancel) if cloud == "filen" else ProtonClient(cancel=cancel)


def client_for(job: Job, cancel: threading.Event | None = None) -> Access:
    if isinstance(job, PhotoJob):
        return ProtonPhotos(cancel=cancel)  # der einzige Anbieter mit Fotos, config.validate sorgt dafür
    return DiskClient(job.disk, job.disk_name, cancel) if job.cloud == "disk" else open_client(job.cloud, cancel)
