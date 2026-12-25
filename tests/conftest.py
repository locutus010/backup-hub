import json
from pathlib import Path

import pytest

FAKE = str(Path(__file__).parent / "fakes" / "proton-drive")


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
    monkeypatch.setenv("PROTON_DRIVE_CLI", FAKE)
    # Ohne diese Zeile fände die Suche die echte, angemeldete CLI dieses Rechners.
    monkeypatch.setenv("FILEN_CLI", str(tmp_path / "keine-filen-cli"))


@pytest.fixture
def remote(tmp_path, monkeypatch):
    path = tmp_path / "remote.json"
    monkeypatch.setenv("FAKE_REMOTE", str(path))
    return Remote(path)
