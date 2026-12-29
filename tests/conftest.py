import json
import shutil
from pathlib import Path

import pytest

from backup_hub import disks, engine

FAKE = str(Path(__file__).parent / "fakes" / "proton-drive")
FAKE_FILEN = str(Path(__file__).parent / "fakes" / "filen")
FILEN_ACCOUNT = {"email": "test@example.invalid", "password": "geheim-nur-im-test"}


class Remote:
    """Lesen und Ändern des Fake-Cloud-Zustands."""

    def __init__(self, path: Path):
        self.path = path
        path.write_text(json.dumps({"logged_in": True, "fail": {},
                                    "folders": ["/my-files"], "files": {}}))

    @property
    def files(self) -> dict[str, list[str]]:
        return json.loads(self.path.read_text())["files"]

    @property
    def folders(self) -> list[str]:
        return json.loads(self.path.read_text())["folders"]

    @property
    def trashed(self) -> dict[str, list[str]]:
        return json.loads(self.path.read_text()).get("trashed", {})

    def folder(self, path: str) -> None:
        parts = path.strip("/").split("/")
        paths = ["/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1)]
        self.patch(folders=[*self.folders, *(p for p in paths if p not in self.folders)])

    def put(self, path: str, text: str, mtime: float = 1767225600.0) -> None:
        """Neue Datei oder neue Version, als hätte sie ein anderes Gerät hochgeladen."""
        self.folder(path.rsplit("/", 1)[0])
        state = json.loads(self.path.read_text())
        self.patch(files=state["files"] | {path: [*state["files"].get(path, []), text]},
                   mtimes=state.get("mtimes", {}) | {path: mtime})

    def photo(self, uid: str, name: str | None, text: str, taken: str = "2026-12-05T12:00:00.000Z", **more) -> None:
        """Ein Foto in der Zeitleiste."""
        photos = json.loads(self.path.read_text()).get("photos", {})
        self.patch(photos=photos | {uid: {"name": name, "text": text, "taken": taken} | more})

    def drop_photo(self, uid: str) -> None:
        photos = json.loads(self.path.read_text())["photos"]
        self.patch(photos={u: p for u, p in photos.items() if u != uid})

    @property
    def calls(self) -> list[list[str]]:
        """Alle Aufrufe der CLI, sobald patch(calls=[]) das Mitschreiben eingeschaltet hat."""
        return json.loads(self.path.read_text())["calls"]

    def drop(self, path: str) -> None:
        inside = lambda p: p == path or p.startswith(path + "/")
        self.patch(files={p: v for p, v in self.files.items() if not inside(p)},
                   folders=[p for p in self.folders if not inside(p)])

    def patch(self, **values) -> None:
        draft = self.path.with_suffix(".draft")
        draft.write_text(json.dumps(json.loads(self.path.read_text()) | values))
        draft.replace(self.path)  # nie halb lesbar, die CLI läuft teils gleichzeitig


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    for name in ("CONFIG", "STATE"):
        monkeypatch.setenv(f"BACKUP_HUB_{name}_DIR", str(tmp_path / name.lower()))
    monkeypatch.delenv("BACKUP_HUB_NAS_ROOT", raising=False)
    monkeypatch.delenv("BACKUP_HUB_DISK_ROOT", raising=False)
    monkeypatch.setenv("PROTON_DRIVE_CLI", FAKE)
    # Abmelden löscht Dateien der CLI: nie die der echten Anmeldung dieses Rechners.
    monkeypatch.delenv("PROTON_DRIVE_CREDENTIALS_STORE", raising=False)
    monkeypatch.setenv("PROTON_DRIVE_CACHE_DIR", str(tmp_path / "proton"))
    # Ohne diese Zeilen fände die Suche die echte, angemeldete CLI dieses Rechners.
    monkeypatch.setenv("FILEN_CLI", FAKE_FILEN)
    monkeypatch.setenv("FILEN_CLI_DATA_DIR", str(tmp_path / "filen"))
    monkeypatch.setenv("FAKE_FILEN", str(tmp_path / "fehlt.json"))
    monkeypatch.setattr(engine, "RECONNECT", (0.0, 0.0, 0.0))


@pytest.fixture
def slot(tmp_path, monkeypatch):
    """Steckplatz für Platten: slot("name") schließt eine an, slot.unplug("name") zieht sie ab, ihr Inhalt bleibt erhalten."""
    root, away, mounted = tmp_path / "offline", tmp_path / "abgezogen", set()
    root.mkdir(), away.mkdir()
    monkeypatch.setenv("BACKUP_HUB_DISK_ROOT", str(root))
    monkeypatch.setattr(disks, "is_mount", lambda path: Path(path) == root or Path(path).name in mounted)

    def plug(name="platte"):
        if (away / name).exists():
            if (root / name).exists():
                shutil.rmtree(root / name)
            (away / name).rename(root / name)
        (root / name).mkdir(exist_ok=True)
        mounted.add(name)
        return root / name

    def unplug(name="platte"):
        mounted.discard(name)
        (root / name).rename(away / name)
        (root / name).mkdir()  # so sieht der leere Einhängepunkt aus

    plug.unplug, plug.root = unplug, root
    return plug


@pytest.fixture
def remote(tmp_path, monkeypatch):
    path = tmp_path / "remote.json"
    monkeypatch.setenv("FAKE_REMOTE", str(path))
    return Remote(path)


class FilenRemote(Remote):
    """Dieselbe Bedienung für den Zustand der Fake-Filen-CLI. Die Wurzel ist ""."""

    def __init__(self, path: Path):
        self.path = path
        path.write_text(json.dumps({"folders": [""], "files": {}, "uids": {}, "mtimes": {}, "serial": 0,
                                    "trashed": {}, "fail": {}, "account": FILEN_ACCOUNT}))

    @property
    def uids(self) -> dict[str, str]:
        return json.loads(self.path.read_text())["uids"]

    @property
    def mtimes(self) -> dict[str, float]:
        return json.loads(self.path.read_text())["mtimes"]

    def folder(self, path: str) -> None:
        parts = path.strip("/").split("/")
        paths = ["/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1)] if path.strip("/") else []
        for new in (p for p in paths if p not in self.folders):
            serial = json.loads(self.path.read_text())["serial"] + 1
            self.patch(folders=[*self.folders, new], uids=self.uids | {new: f"k{serial}"}, serial=serial)

    def put(self, path: str, text: str, mtime: float = 1767225600.0) -> None:
        super().put(path, text, mtime)
        serial = json.loads(self.path.read_text())["serial"] + 1
        self.patch(uids=self.uids | {path: f"k{serial}"}, serial=serial)


@pytest.fixture
def filen_cloud(tmp_path, monkeypatch):
    """Angemeldetes Filen-Konto."""
    path = tmp_path / "filen.json"
    monkeypatch.setenv("FAKE_FILEN", str(path))
    (tmp_path / "filen").mkdir()
    (tmp_path / "filen" / ".filen-cli-auth-config").write_text("angemeldet")
    return FilenRemote(path)
