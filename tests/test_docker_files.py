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


def test_compose_loads_the_published_image():
    assert re.search(r"^    image: ghcr\.io/locutus010/backup-hub:latest$", COMPOSE, re.M)
    assert "build:" not in COMPOSE  # sonst baut der Stack selbst, statt das fertige Image zu laden


def test_image_carries_the_licence_of_the_cli():
    assert "Copyright (c) 2025-2026 Proton AG" in (ROOT / "backup_hub" / "PROTON-CLI-LICENSE.txt").read_text()


def test_image_is_tested_before_it_is_published():
    steps = (ROOT / ".github" / "workflows" / "image.yml").read_text()
    assert steps.index("pytest") < steps.index("smoke-image.sh") < steps.index("push: true")
    assert "compose.yaml" in (ROOT / "tests" / "smoke-image.sh").read_text()


def test_release_number_matches_the_package():
    package = re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(), re.M)[1]
    assert f'"{package}"' in (ROOT / "backup_hub" / "__init__.py").read_text()


def test_readme_shows_the_same_stack_as_the_file():
    shown = re.search(r"```yaml\n(.*?)```", (ROOT / "README.md").read_text(), re.S)[1]
    plain = [re.sub(r"\s+#.*", "", line) for line in COMPOSE.splitlines() if not line.lstrip().startswith("#")]
    assert shown.splitlines() == plain


def test_build_log_does_not_print_the_github_event():
    """Es enthält die echte Mailadresse des Kontos, und die Logs sind öffentlich."""
    steps = (ROOT / ".github" / "workflows" / "image.yml").read_text()
    assert re.search(r"^  BUILDX_METADATA_PROVENANCE: disabled$", steps, re.M)
    assert re.search(r'^  DOCKER_BUILD_SUMMARY: "false"$', steps, re.M)
    assert re.search(r'^  DOCKER_BUILD_RECORD_UPLOAD: "false"$', steps, re.M)
    assert steps.count("uses: docker/build-push-action") == len(re.findall(r"^          provenance: false$", steps, re.M)) == 2
