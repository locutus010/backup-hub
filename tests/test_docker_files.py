"""Das Image lässt sich hier nicht bauen; geprüft wird, dass seine Dateien zum Code passen."""
import re
from pathlib import Path

from backup_hub import clis

ROOT = Path(__file__).parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text()
COMPOSE = (ROOT / "compose.yaml").read_text()
CODE = "\n".join(p.read_text() for p in (ROOT / "backup_hub").rglob("*.py"))


def test_runs_without_root():
    assert re.search(r"^USER 99:100$", DOCKERFILE, re.M)
    assert "no-new-privileges" in COMPOSE and re.search(r"cap_drop:\s*\[ALL\]", COMPOSE) and "read_only: true" in COMPOSE


def test_image_contains_no_cli():
    """Sie liegen unter /config und werden dort in fester Version mit fester Prüfsumme geladen."""
    assert not re.search(r"proton-drive|filen-cli|^ADD|https?://(?!github.com/locutus010|127)", DOCKERFILE, re.M)
    assert not list((ROOT / "backup_hub").glob("*LICENSE*"))
    for release in clis.TESTED.values():
        assert release.url.startswith("https://") and release.version in release.url
        assert re.fullmatch("[0-9a-f]{%d}" % {"sha512": 128, "sha256": 64}[release.algorithm], release.digest)


def test_environment_names_exist_in_code():
    names = set(re.findall(r"\b(BACKUP_HUB_\w+|PROTON_DRIVE_CLI|FILEN_CLI\w*)=", DOCKERFILE))
    assert names >= {"FILEN_CLI_DATA_DIR", "BACKUP_HUB_CONFIG_DIR", "BACKUP_HUB_STATE_DIR", "BACKUP_HUB_NAS_ROOT"}
    assert all(f'"{name}"' in CODE for name in names)
    assert "PROTON_DRIVE_CREDENTIALS_STORE=unsafe_file" in DOCKERFILE and "FILEN_CLI_DATA_DIR=/config/filen" in DOCKERFILE


def test_port_and_health_match_the_server():
    assert re.search(r'CMD \["backup-hub", "web", "--host", "0\.0\.0\.0"\]', DOCKERFILE)
    assert "8765/health" in DOCKERFILE and "default=8765" in CODE and '"8765:8765"' in COMPOSE


def test_image_contains_nothing_private():
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert ignored[0] == "*" and set(ignored[1:]) == {"!pyproject.toml", "!backup_hub", "**/__pycache__"}


def test_compose_loads_the_published_image():
    assert re.search(r"^    image: ghcr\.io/locutus010/backup-hub:latest$", COMPOSE, re.M)
    assert "build:" not in COMPOSE  # sonst baut der Stack selbst, statt das fertige Image zu laden


def test_image_is_tested_before_it_is_published():
    steps = (ROOT / ".github" / "workflows" / "image.yml").read_text()
    assert steps.index("pytest") < steps.index("smoke-image.sh") < steps.index("push: true")
    assert "compose.yaml" in (ROOT / "tests" / "smoke-image.sh").read_text()


def test_release_number_matches_the_package():
    package = re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(), re.M)[1]
    assert f'"{package}"' in (ROOT / "backup_hub" / "__init__.py").read_text()


def test_readme_names_the_tested_versions():
    readme = (ROOT / "README.md").read_text()
    assert all(release.version in readme for release in clis.TESTED.values())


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
