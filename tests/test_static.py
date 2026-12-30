"""Prüft die Dateien der Oberfläche, ohne Browser."""
import re
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "backup_hub" / "web" / "static"
SCRIPTS = sorted(STATIC.glob("*.js"))


def text(name):
    return (STATIC / name).read_text()


def test_page_uses_no_external_addresses():
    for path in [*SCRIPTS, STATIC / "index.html", STATIC / "app.css"]:
        found = set(re.findall(r"(?:https?:)?//[\w.-]+\.\w+[^\s\"'`)]*", path.read_text()))
        assert found <= {"http://www.w3.org/2000/svg"}, path.name


def test_page_has_no_inline_script_or_style():
    page = text("index.html")
    assert re.findall(r"<script(?![^>]*\ssrc=)", page) == [] and "<style" not in page
    assert not re.search(r"\s(style|on\w+)=", page)
    for path in SCRIPTS:
        assert not re.search(r"""setAttribute\(\s*["'](style|on)|cssText""", path.read_text()), path.name


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_script_never_builds_html_from_text(path):
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc",
                         path.read_text())


def test_every_referenced_file_exists():
    page = text("index.html")
    names = set(re.findall(r'(?:src|href)="/([^"#]+)"', page))
    names |= {n for p in SCRIPTS for n in re.findall(r'from "\./([^"]+)"', p.read_text())}
    names |= set(re.findall(r"url\(/([^)]+)\)", text("app.css")))
    assert {"app.js", "app.css", "schibsted-grotesk.woff2"} <= names
    assert all((STATIC / n).is_file() for n in names)


def test_static_files_are_packaged(tmp_path):
    subprocess.run(["uv", "build", "--wheel", "--offline", "-o", str(tmp_path)], cwd=ROOT, check=True, capture_output=True)
    [wheel] = tmp_path.glob("*.whl")
    packed = {n.rsplit("/", 1)[1] for n in zipfile.ZipFile(wheel).namelist() if "/web/static/" in n}
    assert packed == {p.name for p in STATIC.iterdir()}


def test_page_shows_the_product_name():
    assert "<title>Backup Hub</title>" in text("index.html")
    package = [p for p in (ROOT / "backup_hub").rglob("*") if p.suffix in (".py", ".js", ".html", ".css")]
    assert package and not [p.name for p in package if "protonback" in p.read_text().lower()]


def test_connecting_says_that_the_program_is_unofficial():
    assert "kein offizielles Programm von Proton oder Filen" in text("connect.js")


@pytest.mark.parametrize("path", [p for p in SCRIPTS if p.name not in ("cloud.js", "connect.js")], ids=lambda p: p.name)
def test_only_the_connection_pages_name_a_provider(path):
    """Alle anderen Texte gelten für beide Clouds, Namen und Pfade nennt die Schnittstelle."""
    assert not re.search(r"Proton|Filen|my-files|/api/settings.*root", path.read_text())


def test_order_can_be_changed_without_dragging():
    """Der Griff ist nur für Maus und Finger, Tastatur und Vorleseprogramme brauchen das Menü."""
    script = text("jobs.js")
    assert '"Nach oben"' in script and '"Nach unten"' in script and 'role: "status"' in script


def test_login_fields_are_not_remembered():
    assert text("connect.js").count('autocomplete: "off"') == 3
