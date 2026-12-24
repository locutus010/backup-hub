"""Das Image lässt sich hier nicht bauen; geprüft wird, dass seine Dateien zum Code passen."""
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text()
COMPOSE = (ROOT / "compose.yaml").read_text()
CODE = "\n".join(p.read_text() for p in (ROOT / "backup_hub").rglob("*.py"))


def test_runs_without_root():
    assert re.search(r"^USER 99:100$", DOCKERFILE, re.M)
    assert "no-new-privileges" in COMPOSE and re.search(r"cap_drop:\s*\[ALL\]", COMPOSE) and "read_only: true" in COMPOSE


def test_cli_version_and_checksum_are_fixed():
    assert "/cli/0.9.0/linux-x64/proton-drive" in DOCKERFILE
    assert re.search(r"\b[0-9a-f]{128}\b", DOCKERFILE) and "sha512sum -c" in DOCKERFILE


def test_environment_names_exist_in_code():
    names = set(re.findall(r"\b(BACKUP_HUB_\w+|PROTON_DRIVE_CLI)=", DOCKERFILE))
    assert names >= {"BACKUP_HUB_CONFIG_DIR", "BACKUP_HUB_STATE_DIR", "BACKUP_HUB_NAS_ROOT"}
    assert all(f'"{name}"' in CODE for name in names)
    assert "PROTON_DRIVE_CREDENTIALS_STORE=unsafe_file" in DOCKERFILE


def test_port_and_health_match_the_server():
    assert re.search(r'CMD \["backup-hub", "web", "--host", "0\.0\.0\.0"\]', DOCKERFILE)
    assert "8765/health" in DOCKERFILE and "default=8765" in CODE and '"8765:8765"' in COMPOSE


def test_image_contains_nothing_private():
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert ignored[0] == "*" and set(ignored[1:]) == {"!pyproject.toml", "!backup_hub", "**/__pycache__"}
