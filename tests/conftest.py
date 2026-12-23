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

    def patch(self, **values) -> None:
        self.path.write_text(json.dumps(json.loads(self.path.read_text()) | values))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    for name in ("CONFIG", "STATE", "SYSTEMD"):
        monkeypatch.setenv(f"PROTONBACK_{name}_DIR", str(tmp_path / name.lower()))
    monkeypatch.setenv("PROTON_DRIVE_CLI", FAKE)


@pytest.fixture
def remote(tmp_path, monkeypatch):
    path = tmp_path / "remote.json"
    monkeypatch.setenv("FAKE_REMOTE", str(path))
    return Remote(path)
