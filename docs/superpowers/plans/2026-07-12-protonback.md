# protonback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Terminal-Backup-Tool `protonback`, das NAS-Mounts auf Proton Drive sichert (Mirror + datiertes Archiv) — headless per systemd-Timer, bedient über eine Textual-TUI.

**Architecture:** Zwei Einstiegspunkte über ein Python-Paket: `protonback run` (headless Engine, vom systemd-User-Timer aufgerufen) und `protonback tui` (Textual-Cockpit). Gemeinsamer Zustand: `config.toml` (Quellen, Zeitplan, Aufbewahrung), SQLite-Index (Datei-Metadaten für schnelle Diffs + Lauf-Historie) und Log-Dateien pro Lauf. Die offizielle Proton Drive CLI wird als Subprozess mit `--json` angesteuert; ein dünner Wrapper (`proton.py`) isoliert deren genaue Syntax.

**Tech Stack:** Python ≥ 3.12, uv, Textual, tomli-w, pytest, pytest-asyncio. Spec: `nas-backup/docs/superpowers/specs/2026-07-12-protonback-design.md`.

## Global Constraints

- Alle Befehle laufen im Projektverzeichnis `/home/locutus010/claude/nas-backup/` (Git-Repo-Wurzel ist `/home/locutus010/claude/`).
- Python ≥ 3.12; Abhängigkeiten nur: `textual`, `tomli-w` (Runtime) und `pytest`, `pytest-asyncio` (dev).
- Alle Pfade sind per Umgebungsvariable übersteuerbar (für Tests): `PROTONBACK_CONFIG_DIR`, `PROTONBACK_STATE_DIR`, `PROTONBACK_SYSTEMD_DIR`.
- UI-Texte und Meldungen auf Deutsch, Code-Bezeichner auf Englisch.
- Tests dürfen NIE ein echtes Proton-Konto brauchen — die CLI wird durch `tests/fakes/proton-drive` ersetzt.
- Die Engine darf bei fehlgeschlagenem Preflight (Mount fehlt / Session abgelaufen) keinerlei Remote-Änderungen ausführen.
- Commits: Conventional Commits (`feat:`, `test:`, `chore:`, `docs:`), Suffix `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.
- SQLite-Verbindung mit `check_same_thread=False` (TUI-Worker-Thread nutzt dieselbe DB); Schreib-Serialisierung übernimmt der Run-Lock.

---

### Task 1: Projekt-Scaffold (uv, Paket, pytest grün)

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `protonback/__init__.py`
- Test: `tests/test_smoke.py`

**Interfaces:**
- Produces: installierbares Paket `protonback` mit Script-Entry `protonback = protonback.__main__:main` (Task 8 liefert `__main__`), lauffähiges `uv run pytest`.

- [ ] **Step 1: uv installieren (falls nicht vorhanden)**

Run: `command -v uv || (curl -LsSf https://astral.sh/uv/install.sh | sh)`
Danach: `export PATH="$HOME/.local/bin:$PATH"` und `uv --version` → Version wird ausgegeben.

- [ ] **Step 2: Projektdateien anlegen**

`pyproject.toml`:

```toml
[project]
name = "protonback"
version = "0.1.0"
description = "NAS→Proton-Drive-Backup mit Terminal-UI"
requires-python = ">=3.12"
dependencies = [
    "textual>=0.58",
    "tomli-w>=1.0",
]

[project.scripts]
protonback = "protonback.__main__:main"

[dependency-groups]
dev = [
    "pytest>=8",
    "pytest-asyncio>=0.23",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[tool.hatch.build.targets.wheel]
packages = ["protonback"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

`.gitignore`:

```
.venv/
__pycache__/
.pytest_cache/
*.egg-info/
```

`protonback/__init__.py`:

```python
__version__ = "0.1.0"
```

`tests/test_smoke.py`:

```python
import protonback


def test_package_importable():
    assert protonback.__version__ == "0.1.0"
```

- [ ] **Step 3: Umgebung aufbauen und Tests laufen lassen**

Run: `uv sync && uv run pytest -v`
Expected: `1 passed`

- [ ] **Step 4: Commit**

```bash
git add pyproject.toml .gitignore protonback/__init__.py tests/test_smoke.py uv.lock
git commit -m "chore: protonback-Projektgerüst mit uv und pytest"
```

---

### Task 2: Proton-CLI-Verifikation (Findings-Dokument)

**Files:**
- Create: `docs/proton-cli-findings.md`

**Interfaces:**
- Produces: dokumentierte reale CLI-Syntax; Task 6 gleicht seine Kommando-Konstanten damit ab.

- [ ] **Step 1: CLI suchen bzw. installieren**

Run: `command -v proton-drive || echo "FEHLT"`
Falls FEHLT: offizielles Binary von Proton beziehen (Download-Quelle laut https://proton.me/blog/proton-drive-cli bzw. https://proton.me/support/drive-cli, nach `~/.local/bin/proton-drive` legen, `chmod +x`). Falls in dieser Umgebung nicht ohne Nutzerinteraktion installierbar: im Findings-Dokument als „offen" vermerken und mit den Annahmen aus Schritt 3 weiterarbeiten.

- [ ] **Step 2: Hilfetexte erheben (nur wenn CLI vorhanden)**

Run: `proton-drive --help; proton-drive filesystem --help; proton-drive filesystem upload --help; proton-drive auth --help; proton-drive trash --help 2>&1 | head -50`

- [ ] **Step 3: Findings dokumentieren**

`docs/proton-cli-findings.md` — folgende Fragen beantworten (bei fehlender CLI: Spalte „Annahme" ausfüllen, Status „offen"):

```markdown
# Proton Drive CLI — Befunde

| Frage | Befund / Annahme | Status |
|---|---|---|
| Binary installiert, Version? | … | … |
| Listing-Befehl + JSON-Felder? | Annahme: `filesystem list <pfad> --json` → `[{"name","path","type","size"}]` | … |
| Upload-Syntax + Conflict-Werte? | Annahme: `filesystem upload <lokal> <remote-ordner> --conflict-strategy replace` | … |
| Legt Upload Zielordner automatisch an? | Annahme: ja | … |
| Download-Syntax? | Annahme: `filesystem download <remote-datei> <lokaler-ordner>` | … |
| Serverseitiges move/rename vorhanden? | Annahme: `filesystem move <quelle> <ziel-ordner>`; falls nein → Engine-Fallback (Spec) | … |
| Löschen/Trash-Syntax? | Annahme: `trash <remote-pfad>` | … |
| Session-Prüfung? | Annahme: Listing von `/` schlägt bei fehlender Anmeldung mit Auth-Fehlertext fehl | … |
| Login-Befehl? | Annahme: `auth login` (öffnet Browser) | … |
```

Wichtig: Weicht die reale Syntax ab, werden in Task 6 NUR die Kommando-Konstanten in `protonback/proton.py` angepasst — die Methodensignaturen bleiben stabil.

- [ ] **Step 4: Commit**

```bash
git add docs/proton-cli-findings.md
git commit -m "docs: Befunde zur Proton-Drive-CLI-Syntax"
```

---

### Task 3: config.py (TOML laden/speichern, Pfad-Overrides)

**Files:**
- Create: `protonback/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `config_dir() -> Path`, `state_dir() -> Path`, `config_path() -> Path`, `@dataclass Source(name, local_path, remote_path, require_mount=True)`, `@dataclass Config(remote_root="/backup/nas", archive_root="/backup/archive", archive_keep_days=90, schedule="*-*-* 03:00:00", sources=[])`, `load(path=None) -> Config`, `save(cfg, path=None) -> None` (wirft `ValueError` bei doppelten/leeren Quellen).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_config.py`:

```python
import pytest

from protonback import config
from protonback.config import Config, Source


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))


def test_defaults_when_no_file_exists():
    cfg = config.load()
    assert cfg.remote_root == "/my-files/backup/nas"
    assert cfg.archive_root == "/my-files/backup/archive"
    assert cfg.archive_keep_days == 90
    assert cfg.sources == []


def test_save_and_load_roundtrip():
    cfg = Config(
        remote_root="/b/nas",
        archive_root="/b/archiv",
        archive_keep_days=30,
        schedule="*-*-* 02:00:00",
        sources=[Source("fotos", "/mnt/nas/fotos", "fotos", require_mount=False)],
    )
    config.save(cfg)
    loaded = config.load()
    assert loaded == cfg


def test_save_rejects_duplicate_source_names():
    cfg = Config(sources=[
        Source("a", "/x", "a"),
        Source("a", "/y", "b"),
    ])
    with pytest.raises(ValueError):
        config.save(cfg)


def test_save_rejects_incomplete_source():
    cfg = Config(sources=[Source("", "/x", "a")])
    with pytest.raises(ValueError):
        config.save(cfg)


def test_env_override_wins():
    assert str(config.config_dir()).endswith("cfg")
    assert str(config.state_dir()).endswith("state")
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL (`ModuleNotFoundError` / `ImportError`)

- [ ] **Step 3: Implementierung**

`protonback/config.py`:

```python
from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import tomli_w


def config_dir() -> Path:
    default = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_CONFIG_DIR", str(default)))


def state_dir() -> Path:
    default = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "protonback"
    return Path(os.environ.get("PROTONBACK_STATE_DIR", str(default)))


def config_path() -> Path:
    return config_dir() / "config.toml"


@dataclass
class Source:
    name: str
    local_path: str
    remote_path: str
    require_mount: bool = True


@dataclass
class Config:
    # Reale Proton-Drive-Wurzel ist /my-files (siehe docs/proton-cli-findings.md)
    remote_root: str = "/my-files/backup/nas"
    archive_root: str = "/my-files/backup/archive"
    archive_keep_days: int = 90
    schedule: str = "*-*-* 03:00:00"
    sources: list[Source] = field(default_factory=list)


def load(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text())
    general = data.get("general", {})
    return Config(
        remote_root=general.get("remote_root", Config.remote_root),
        archive_root=general.get("archive_root", Config.archive_root),
        archive_keep_days=int(general.get("archive_keep_days", Config.archive_keep_days)),
        schedule=general.get("schedule", Config.schedule),
        sources=[Source(**s) for s in data.get("sources", [])],
    )


def save(cfg: Config, path: Path | None = None) -> None:
    names = [s.name for s in cfg.sources]
    if len(names) != len(set(names)):
        raise ValueError("Quellen-Namen müssen eindeutig sein.")
    for s in cfg.sources:
        if not s.name or not s.local_path or not s.remote_path:
            raise ValueError("Quelle unvollständig: Name, lokaler Pfad und Remote-Pfad sind Pflicht.")
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "general": {
            "remote_root": cfg.remote_root,
            "archive_root": cfg.archive_root,
            "archive_keep_days": cfg.archive_keep_days,
            "schedule": cfg.schedule,
        },
        "sources": [asdict(s) for s in cfg.sources],
    }
    path.write_text(tomli_w.dumps(doc))
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_config.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/config.py tests/test_config.py
git commit -m "feat: Konfiguration (TOML, XDG-Pfade, Env-Overrides)"
```

---

### Task 4: db.py (SQLite-Index, Lauf-Historie, Run-Lock)

**Files:**
- Create: `protonback/db.py`
- Create: `protonback/diff.py` (nur `FileStat`, Rest folgt in Task 5)
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `FileStat` (definiert hier vorab in `diff.py`).
- Produces: `Database(path)` mit `entries(source) -> dict[str, FileStat]`, `upsert_file(source, relpath, stat: FileStat)`, `remove_file(source, relpath)`, `start_run(log_path: str) -> int`, `finish_run(run_id, status, *, new=0, changed=0, deleted=0, failed=0, message="")`, `last_runs(limit=20) -> list[RunRow]`; `RunRow`-Dataclass; `RunLock(path)`-Contextmanager, wirft `AlreadyRunning`.

- [ ] **Step 1: FileStat vorab anlegen**

`protonback/diff.py` (Startinhalt — wird in Task 5 erweitert):

```python
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int
```

- [ ] **Step 2: Failing Tests schreiben**

`tests/test_db.py`:

```python
import pytest

from protonback.db import AlreadyRunning, Database, RunLock
from protonback.diff import FileStat


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "index.sqlite")


def test_upsert_and_entries(db):
    db.upsert_file("docs", "a.txt", FileStat(5, 100))
    db.upsert_file("docs", "a.txt", FileStat(7, 200))
    db.upsert_file("other", "b.txt", FileStat(1, 1))
    assert db.entries("docs") == {"a.txt": FileStat(7, 200)}


def test_remove_file(db):
    db.upsert_file("docs", "a.txt", FileStat(5, 100))
    db.remove_file("docs", "a.txt")
    assert db.entries("docs") == {}


def test_run_lifecycle(db):
    run_id = db.start_run("/tmp/log")
    db.finish_run(run_id, "ok", new=3, changed=1, message="")
    runs = db.last_runs()
    assert len(runs) == 1
    assert runs[0].status == "ok"
    assert runs[0].new_count == 3
    assert runs[0].finished_at is not None
    assert runs[0].log_path == "/tmp/log"


def test_last_runs_orders_newest_first(db):
    first = db.start_run("a")
    db.finish_run(first, "ok")
    second = db.start_run("b")
    db.finish_run(second, "failed")
    runs = db.last_runs()
    assert [r.log_path for r in runs] == ["b", "a"]


def test_run_lock_blocks_second_acquire(tmp_path):
    lock_path = tmp_path / "run.lock"
    with RunLock(lock_path):
        with pytest.raises(AlreadyRunning):
            with RunLock(lock_path):
                pass
    # nach Freigabe wieder möglich
    with RunLock(lock_path):
        pass
```

- [ ] **Step 3: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_db.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.db`)

- [ ] **Step 4: Implementierung**

`protonback/db.py`:

```python
from __future__ import annotations

import fcntl
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from protonback.diff import FileStat

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    source TEXT NOT NULL,
    relpath TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL,
    PRIMARY KEY (source, relpath)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    new_count INTEGER NOT NULL DEFAULT 0,
    changed_count INTEGER NOT NULL DEFAULT 0,
    deleted_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT ''
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class RunRow:
    id: int
    started_at: str
    finished_at: str | None
    status: str
    new_count: int
    changed_count: int
    deleted_count: int
    failed_count: int
    message: str
    log_path: str


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: TUI-Worker-Thread schreibt, Run-Lock serialisiert Läufe
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def entries(self, source: str) -> dict[str, FileStat]:
        rows = self.conn.execute(
            "SELECT relpath, size, mtime_ns FROM files WHERE source = ?", (source,)
        )
        return {r["relpath"]: FileStat(r["size"], r["mtime_ns"]) for r in rows}

    def upsert_file(self, source: str, relpath: str, stat: FileStat) -> None:
        self.conn.execute(
            "INSERT INTO files (source, relpath, size, mtime_ns, uploaded_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(source, relpath) DO UPDATE SET size=excluded.size,"
            " mtime_ns=excluded.mtime_ns, uploaded_at=excluded.uploaded_at",
            (source, relpath, stat.size, stat.mtime_ns, _now()),
        )
        self.conn.commit()

    def remove_file(self, source: str, relpath: str) -> None:
        self.conn.execute(
            "DELETE FROM files WHERE source = ? AND relpath = ?", (source, relpath)
        )
        self.conn.commit()

    def start_run(self, log_path: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, status, log_path) VALUES (?, 'running', ?)",
            (_now(), log_path),
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(
        self,
        run_id: int,
        status: str,
        *,
        new: int = 0,
        changed: int = 0,
        deleted: int = 0,
        failed: int = 0,
        message: str = "",
    ) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, status=?, new_count=?, changed_count=?,"
            " deleted_count=?, failed_count=?, message=? WHERE id=?",
            (_now(), status, new, changed, deleted, failed, message, run_id),
        )
        self.conn.commit()

    def last_runs(self, limit: int = 20) -> list[RunRow]:
        rows = self.conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [RunRow(**dict(r)) for r in rows]


class AlreadyRunning(RuntimeError):
    pass


class RunLock:
    """Exklusiver Datei-Lock, verhindert parallele Backup-Läufe."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "w")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._fh.close()
            self._fh = None
            raise AlreadyRunning("Ein Backup-Lauf ist bereits aktiv.")
        return self

    def __exit__(self, *exc) -> None:
        if self._fh is not None:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None
```

- [ ] **Step 5: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_db.py -v`
Expected: alle PASS

- [ ] **Step 6: Commit**

```bash
git add protonback/db.py protonback/diff.py tests/test_db.py
git commit -m "feat: SQLite-Index, Lauf-Historie und Run-Lock"
```

---

### Task 5: diff.py (Scan, Diff, Archiv-Pfad)

**Files:**
- Modify: `protonback/diff.py`
- Test: `tests/test_diff.py`

**Interfaces:**
- Consumes: `FileStat` (Task 4).
- Produces: `scan_source(root: Path) -> dict[str, FileStat]` (rekursiv, überspringt Symlinks und Verzeichnisse, Schlüssel = POSIX-Relativpfad), `@dataclass Diff(new: list[str], changed: list[str], deleted: list[str])` (jeweils sortiert), `compute_diff(local, indexed) -> Diff`, `archive_dir(archive_root: str, day: date) -> str` (`"/backup/archive/2026-07-12"`).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_diff.py`:

```python
from datetime import date

from protonback.diff import FileStat, archive_dir, compute_diff, scan_source


def test_scan_source_finds_nested_files_skips_symlinks(tmp_path):
    (tmp_path / "a.txt").write_text("aa")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("b")
    (tmp_path / "link.txt").symlink_to(tmp_path / "a.txt")
    result = scan_source(tmp_path)
    assert set(result) == {"a.txt", "sub/b.txt"}
    assert result["a.txt"].size == 2


def test_compute_diff_categories():
    local = {
        "neu.txt": FileStat(1, 1),
        "gleich.txt": FileStat(2, 2),
        "anders.txt": FileStat(3, 99),
    }
    indexed = {
        "gleich.txt": FileStat(2, 2),
        "anders.txt": FileStat(3, 3),
        "weg.txt": FileStat(4, 4),
    }
    d = compute_diff(local, indexed)
    assert d.new == ["neu.txt"]
    assert d.changed == ["anders.txt"]
    assert d.deleted == ["weg.txt"]


def test_compute_diff_empty_index_means_all_new():
    d = compute_diff({"a": FileStat(1, 1), "b": FileStat(2, 2)}, {})
    assert d.new == ["a", "b"]
    assert d.changed == [] and d.deleted == []


def test_archive_dir_format():
    assert archive_dir("/backup/archive/", date(2026, 7, 12)) == "/backup/archive/2026-07-12"
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_diff.py -v`
Expected: FAIL (`ImportError: cannot import name 'scan_source'`)

- [ ] **Step 3: Implementierung**

`protonback/diff.py` (vollständiger neuer Inhalt):

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int


@dataclass
class Diff:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)


def scan_source(root: Path) -> dict[str, FileStat]:
    result: dict[str, FileStat] = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        st = path.stat()
        result[path.relative_to(root).as_posix()] = FileStat(st.st_size, st.st_mtime_ns)
    return result


def compute_diff(
    local: Mapping[str, FileStat], indexed: Mapping[str, FileStat]
) -> Diff:
    diff = Diff()
    for relpath, stat in local.items():
        old = indexed.get(relpath)
        if old is None:
            diff.new.append(relpath)
        elif (old.size, old.mtime_ns) != (stat.size, stat.mtime_ns):
            diff.changed.append(relpath)
    diff.deleted = sorted(set(indexed) - set(local))
    diff.new.sort()
    diff.changed.sort()
    return diff


def archive_dir(archive_root: str, day: date) -> str:
    return f"{archive_root.rstrip('/')}/{day.isoformat()}"
```

- [ ] **Step 4: Alle Tests laufen lassen (auch Task 4 darf nicht brechen)**

Run: `uv run pytest -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/diff.py tests/test_diff.py
git commit -m "feat: Quellen-Scan und Diff-Logik"
```

---

### Task 6: Fake-CLI + proton.py (Subprozess-Wrapper)

**Files:**
- Create: `tests/fakes/proton-drive` (ausführbar!)
- Create: `protonback/proton.py`
- Test: `tests/test_proton.py`

**Interfaces:**
- Produces: Exceptions `ProtonError`, `AuthError(ProtonError)`, `UnsupportedOperation(ProtonError)`, `NotFoundError(ProtonError)`; `@dataclass RemoteEntry(name, path, is_dir, size=0)`; `ProtonClient(binary="proton-drive", timeout=3600)` mit `check_session() -> bool`, `list(remote_path) -> list[RemoteEntry]`, `upload(local: Path, remote_dir: str)`, `download(remote_path: str, local_dir: Path)`, `move(remote_path: str, remote_dir: str)`, `delete(remote_path: str)`, Attribut `binary`.
- Fake-Protokoll (== angenommene reale Syntax, Abgleich mit `docs/proton-cli-findings.md`!): Flags stehen stets NACH den Positionsargumenten. Exit 2 = unbekanntes Kommando, Exit 3 = nicht gefunden, Auth-Fehler = Text „not logged in" auf stderr.

- [ ] **Step 1: Fake-CLI schreiben**

`tests/fakes/proton-drive`:

```python
#!/usr/bin/env python3
"""Fake proton-drive CLI für Tests. Remote-Zustand als JSON in $FAKE_REMOTE.

Zustandsformat:
{
  "logged_in": true,
  "no_move": false,        # true => 'filesystem move' meldet unbekanntes Kommando (Exit 2)
  "fail_uploads": 0,       # n > 0 => die nächsten n Uploads schlagen fehl
  "files": {"/backup/nas/docs/a.txt": {"size": 5, "content": "hallo"}}
}
"""
import json
import os
import sys
from pathlib import Path

STATE_PATH = Path(os.environ["FAKE_REMOTE"])


def load():
    return json.loads(STATE_PATH.read_text())


def save(state):
    STATE_PATH.write_text(json.dumps(state, indent=1))


def die(msg, code=1):
    print(msg, file=sys.stderr)
    raise SystemExit(code)


def norm(p):
    return "/" + p.strip("/")


def main():
    args = [a for a in sys.argv[1:] if a != "--json"]
    state = load()
    if not state.get("logged_in", True):
        die("Error: not logged in")

    if args[:2] == ["filesystem", "list"]:
        base = norm(args[2])
        entries = {}
        for path, meta in state["files"].items():
            if not path.startswith(base + "/"):
                continue
            rest = path[len(base) + 1:]
            name = rest.split("/")[0]
            if "/" in rest:
                entries[name] = {"name": name, "path": f"{base}/{name}",
                                 "type": "folder", "size": 0}
            else:
                entries[name] = {"name": name, "path": path,
                                 "type": "file", "size": meta["size"]}
        print(json.dumps(sorted(entries.values(), key=lambda e: e["name"])))
    elif args[:2] == ["filesystem", "upload"]:
        if state.get("fail_uploads", 0) > 0:
            state["fail_uploads"] -= 1
            save(state)
            die("Error: upload failed (simulated)")
        local = Path(args[2])
        dest = norm(args[3]) + "/" + local.name
        state["files"][dest] = {"size": local.stat().st_size,
                                "content": local.read_text(errors="replace")}
        save(state)
    elif args[:2] == ["filesystem", "download"]:
        src = norm(args[2])
        if src not in state["files"]:
            die("Error: not found", 3)
        out = Path(args[3]) / src.rsplit("/", 1)[1]
        out.write_text(state["files"][src].get("content", ""))
    elif args[:2] == ["filesystem", "move"]:
        if state.get("no_move"):
            die("Error: unknown command 'move'", 2)
        src = norm(args[2])
        if src not in state["files"]:
            die("Error: not found", 3)
        dest = norm(args[3]) + "/" + src.rsplit("/", 1)[1]
        state["files"][dest] = state["files"].pop(src)
        save(state)
    elif args[:2] == ["filesystem", "trash"]:
        target = norm(args[2])
        matches = [p for p in state["files"]
                   if p == target or p.startswith(target + "/")]
        if not matches:
            die("Error: not found", 3)
        for p in matches:
            del state["files"][p]
        save(state)
    else:
        die(f"Error: unknown command {' '.join(args)}", 2)


if __name__ == "__main__":
    main()
```

Run: `chmod +x tests/fakes/proton-drive`

- [ ] **Step 2: Failing Tests schreiben**

`tests/test_proton.py`:

```python
import json
from pathlib import Path

import pytest

from protonback.proton import (
    AuthError,
    NotFoundError,
    ProtonClient,
    ProtonError,
    UnsupportedOperation,
)

FAKE = str(Path(__file__).parent / "fakes" / "proton-drive")


@pytest.fixture
def remote(tmp_path, monkeypatch):
    state = tmp_path / "remote.json"
    state.write_text(json.dumps({
        "logged_in": True,
        "files": {"/backup/nas/docs/a.txt": {"size": 5, "content": "hallo"}},
    }))
    monkeypatch.setenv("FAKE_REMOTE", str(state))
    return state


@pytest.fixture
def client():
    return ProtonClient(binary=FAKE)


def test_list_returns_entries(client, remote):
    entries = client.list("/backup/nas/docs")
    assert len(entries) == 1
    assert entries[0].name == "a.txt"
    assert entries[0].is_dir is False
    assert entries[0].size == 5


def test_list_derives_folders(client, remote):
    entries = client.list("/backup/nas")
    assert entries[0].name == "docs"
    assert entries[0].is_dir is True


def test_upload_and_download_roundtrip(client, remote, tmp_path):
    local = tmp_path / "neu.txt"
    local.write_text("inhalt")
    client.upload(local, "/backup/nas/docs")
    out = tmp_path / "out"
    out.mkdir()
    client.download("/backup/nas/docs/neu.txt", out)
    assert (out / "neu.txt").read_text() == "inhalt"


def test_move(client, remote):
    client.move("/backup/nas/docs/a.txt", "/backup/archive/2026-07-12/docs")
    files = json.loads(remote.read_text())["files"]
    assert "/backup/archive/2026-07-12/docs/a.txt" in files
    assert "/backup/nas/docs/a.txt" not in files


def test_delete(client, remote):
    client.delete("/backup/nas/docs/a.txt")
    assert json.loads(remote.read_text())["files"] == {}


def test_auth_error_maps_to_authexception(client, remote):
    state = json.loads(remote.read_text())
    state["logged_in"] = False
    remote.write_text(json.dumps(state))
    with pytest.raises(AuthError):
        client.list("/")
    assert client.check_session() is False


def test_check_session_true(client, remote):
    assert client.check_session() is True


def test_unknown_command_maps_to_unsupported(client, remote):
    state = json.loads(remote.read_text())
    state["no_move"] = True
    remote.write_text(json.dumps(state))
    with pytest.raises(UnsupportedOperation):
        client.move("/backup/nas/docs/a.txt", "/x")


def test_missing_file_maps_to_notfound(client, remote):
    with pytest.raises(NotFoundError):
        client.download("/gibt/es/nicht", Path("/tmp"))


def test_missing_binary_maps_to_protonerror(remote):
    with pytest.raises(ProtonError):
        ProtonClient(binary="/nicht/vorhanden").list("/")
```

- [ ] **Step 3: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_proton.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.proton`)

- [ ] **Step 4: Implementierung**

`protonback/proton.py` — WICHTIG: Kommando-Konstanten gegen `docs/proton-cli-findings.md` (Task 2) abgleichen; bei Abweichung nur die Argumentlisten hier ändern, Signaturen stabil lassen:

```python
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ProtonError(Exception):
    pass


class AuthError(ProtonError):
    pass


class UnsupportedOperation(ProtonError):
    pass


class NotFoundError(ProtonError):
    pass


AUTH_HINTS = ("not logged in", "need to login", "unauthorized", "authentication", "session expired")


@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0


class ProtonClient:
    """Dünner Wrapper um die offizielle proton-drive CLI (--json-Modus)."""

    def __init__(self, binary: str = "proton-drive", timeout: int = 3600):
        self.binary = binary
        self.timeout = timeout

    def _run(self, args: list[str], parse: bool = False):
        try:
            proc = subprocess.run(
                [self.binary, *args, "--json"],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except FileNotFoundError:
            raise ProtonError(
                f"proton-drive nicht gefunden ({self.binary}) — bitte installieren."
            )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            low = err.lower()
            if any(h in low for h in AUTH_HINTS):
                raise AuthError(err)
            if proc.returncode == 2 or "unknown command" in low:
                raise UnsupportedOperation(err)
            if proc.returncode == 3 or "not found" in low:
                raise NotFoundError(err)
            raise ProtonError(err or f"proton-drive Exit-Code {proc.returncode}")
        if parse and proc.stdout.strip():
            return json.loads(proc.stdout)
        return None

    def check_session(self) -> bool:
        try:
            self.list("/")
        except AuthError:
            return False
        return True

    def list(self, remote_path: str) -> list[RemoteEntry]:
        raw = self._run(["filesystem", "list", remote_path], parse=True) or []
        return [
            RemoteEntry(
                name=e["name"],
                path=e["path"],
                is_dir=e.get("type") == "folder",
                size=int(e.get("size", 0)),
            )
            for e in raw
        ]

    def upload(self, local: Path, remote_dir: str) -> None:
        self._run([
            "filesystem", "upload", str(local), remote_dir,
            "--conflict-strategy", "replace",
        ])

    def download(self, remote_path: str, local_dir: Path) -> None:
        self._run(["filesystem", "download", remote_path, str(local_dir)])

    def move(self, remote_path: str, remote_dir: str) -> None:
        self._run(["filesystem", "move", remote_path, remote_dir])

    def delete(self, remote_path: str) -> None:
        self._run(["filesystem", "trash", remote_path])
```

- [ ] **Step 5: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_proton.py -v`
Expected: alle PASS

- [ ] **Step 6: Commit**

```bash
git add tests/fakes/proton-drive protonback/proton.py tests/test_proton.py
git commit -m "feat: Proton-CLI-Wrapper mit Fake-CLI für Tests"
```

---

### Task 7: engine.py (Backup-Orchestrierung)

**Files:**
- Create: `protonback/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**
- Consumes: `Config`/`Source` (Task 3), `Database` (Task 4), `scan_source`/`compute_diff`/`archive_dir`/`FileStat` (Task 5), `ProtonClient` + Exceptions (Task 6).
- Produces: `@dataclass Progress(total, done, current)`, `@dataclass RunResult(status="ok", message="", new=0, changed=0, deleted=0, failed=0)`, `run_backup(cfg, db, client, log, on_progress=None, today=None) -> RunResult`; Modul-Konstanten `RETRIES = 3`, `RETRY_SLEEP = 2.0` (Tests patchen `RETRY_SLEEP` auf 0).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_engine.py`:

```python
import json
import logging
import os
from datetime import date
from pathlib import Path

import pytest

import protonback.engine as engine
from protonback.config import Config, Source
from protonback.db import Database
from protonback.engine import run_backup
from protonback.proton import ProtonClient

FAKE = str(Path(__file__).parent / "fakes" / "proton-drive")
LOG = logging.getLogger("test-engine")


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)


@pytest.fixture
def remote(tmp_path, monkeypatch):
    state = tmp_path / "remote.json"
    state.write_text(json.dumps({"logged_in": True, "files": {}}))
    monkeypatch.setenv("FAKE_REMOTE", str(state))
    return state


def remote_files(remote):
    return json.loads(remote.read_text())["files"]


def patch_remote(remote, **kwargs):
    state = json.loads(remote.read_text())
    state.update(kwargs)
    remote.write_text(json.dumps(state))


@pytest.fixture
def setup(tmp_path, remote):
    src_dir = tmp_path / "quelle"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("hallo")
    (src_dir / "sub").mkdir()
    (src_dir / "sub" / "b.txt").write_text("welt")
    cfg = Config(
        remote_root="/backup/nas",
        archive_root="/backup/archive",
        sources=[Source("docs", str(src_dir), "docs", require_mount=False)],
    )
    db = Database(tmp_path / "index.sqlite")
    client = ProtonClient(binary=FAKE)
    return cfg, db, client, src_dir


def test_first_run_uploads_everything(setup, remote):
    cfg, db, client, src_dir = setup
    result = run_backup(cfg, db, client, LOG)
    assert result.status == "ok"
    assert result.new == 2
    assert "/backup/nas/docs/a.txt" in remote_files(remote)
    assert "/backup/nas/docs/sub/b.txt" in remote_files(remote)
    assert set(db.entries("docs")) == {"a.txt", "sub/b.txt"}


def test_second_run_without_changes_does_nothing(setup, remote):
    cfg, db, client, _ = setup
    run_backup(cfg, db, client, LOG)
    result = run_backup(cfg, db, client, LOG)
    assert result.status == "ok"
    assert result.new == 0 and result.changed == 0 and result.deleted == 0


def test_changed_file_is_archived_then_replaced(setup, remote):
    cfg, db, client, src_dir = setup
    run_backup(cfg, db, client, LOG)
    f = src_dir / "a.txt"
    f.write_text("neuer inhalt")
    os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 10_000_000_000))
    result = run_backup(cfg, db, client, LOG, today=date(2026, 7, 12))
    assert result.changed == 1
    files = remote_files(remote)
    assert files["/backup/nas/docs/a.txt"]["content"] == "neuer inhalt"
    assert "/backup/archive/2026-07-12/docs/a.txt" in files


def test_deleted_file_is_archived_and_deindexed(setup, remote):
    cfg, db, client, src_dir = setup
    run_backup(cfg, db, client, LOG)
    (src_dir / "a.txt").unlink()
    result = run_backup(cfg, db, client, LOG, today=date(2026, 7, 12))
    assert result.deleted == 1
    files = remote_files(remote)
    assert "/backup/nas/docs/a.txt" not in files
    assert "/backup/archive/2026-07-12/docs/a.txt" in files
    assert "a.txt" not in db.entries("docs")


def test_missing_mount_aborts_without_remote_changes(tmp_path, remote):
    src_dir = tmp_path / "kein-mount"
    src_dir.mkdir()
    (src_dir / "x.txt").write_text("x")
    cfg = Config(sources=[Source("docs", str(src_dir), "docs", require_mount=True)])
    db = Database(tmp_path / "index.sqlite")
    result = run_backup(cfg, db, ProtonClient(binary=FAKE), LOG)
    assert result.status == "failed"
    assert "Mount fehlt" in result.message
    assert remote_files(remote) == {}


def test_expired_session_aborts(setup, remote):
    cfg, db, client, _ = setup
    patch_remote(remote, logged_in=False)
    result = run_backup(cfg, db, client, LOG)
    assert result.status == "failed"
    assert "Anmeldung" in result.message


def test_upload_retry_then_success(setup, remote):
    cfg, db, client, _ = setup
    patch_remote(remote, fail_uploads=1)
    result = run_backup(cfg, db, client, LOG)
    assert result.status == "ok"
    assert result.new == 2


def test_permanent_upload_failure_marks_run(setup, remote):
    cfg, db, client, _ = setup
    patch_remote(remote, fail_uploads=99)
    result = run_backup(cfg, db, client, LOG)
    assert result.status == "ok_with_errors"
    assert result.failed == 2
    # nächster Lauf holt die Dateien nach
    patch_remote(remote, fail_uploads=0)
    result2 = run_backup(cfg, db, client, LOG)
    assert result2.status == "ok"
    assert result2.new == 2


def test_move_unsupported_uses_fallback_for_deletions(setup, remote):
    cfg, db, client, src_dir = setup
    run_backup(cfg, db, client, LOG)
    patch_remote(remote, no_move=True)
    (src_dir / "a.txt").unlink()
    result = run_backup(cfg, db, client, LOG, today=date(2026, 7, 12))
    assert result.deleted == 1
    files = remote_files(remote)
    assert "/backup/archive/2026-07-12/docs/a.txt" in files
    assert "/backup/nas/docs/a.txt" not in files


def test_move_unsupported_changed_overwrites_without_archive(setup, remote):
    cfg, db, client, src_dir = setup
    run_backup(cfg, db, client, LOG)
    patch_remote(remote, no_move=True)
    f = src_dir / "a.txt"
    f.write_text("neu")
    os.utime(f, ns=(f.stat().st_atime_ns, f.stat().st_mtime_ns + 10_000_000_000))
    result = run_backup(cfg, db, client, LOG, today=date(2026, 7, 12))
    assert result.changed == 1
    files = remote_files(remote)
    assert files["/backup/nas/docs/a.txt"]["content"] == "neu"
    assert "/backup/archive/2026-07-12/docs/a.txt" not in files


def test_archive_retention_deletes_old_days(setup, remote):
    cfg, db, client, _ = setup
    state = json.loads(remote.read_text())
    state["files"]["/backup/archive/2020-01-01/docs/alt.txt"] = {"size": 1, "content": "x"}
    state["files"]["/backup/archive/2026-07-01/docs/frisch.txt"] = {"size": 1, "content": "y"}
    remote.write_text(json.dumps(state))
    run_backup(cfg, db, client, LOG, today=date(2026, 7, 12))
    files = remote_files(remote)
    assert "/backup/archive/2020-01-01/docs/alt.txt" not in files
    assert "/backup/archive/2026-07-01/docs/frisch.txt" in files


def test_progress_callback_reports_totals(setup, remote):
    cfg, db, client, _ = setup
    seen = []
    run_backup(cfg, db, client, LOG, on_progress=seen.append)
    assert seen[0].total == 2
    assert seen[-1].done == 2
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_engine.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.engine`)

- [ ] **Step 3: Implementierung**

`protonback/engine.py`:

```python
from __future__ import annotations

import logging
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from protonback.config import Config, Source
from protonback.db import Database
from protonback.diff import FileStat, archive_dir, compute_diff, scan_source
from protonback.proton import (
    AuthError,
    NotFoundError,
    ProtonClient,
    ProtonError,
    UnsupportedOperation,
)

RETRIES = 3
RETRY_SLEEP = 2.0


@dataclass
class Progress:
    total: int
    done: int
    current: str


@dataclass
class RunResult:
    status: str = "ok"  # ok | ok_with_errors | failed
    message: str = ""
    new: int = 0
    changed: int = 0
    deleted: int = 0
    failed: int = 0


def run_backup(
    cfg: Config,
    db: Database,
    client: ProtonClient,
    log: logging.Logger,
    on_progress: Callable[[Progress], None] | None = None,
    today: date | None = None,
) -> RunResult:
    today = today or date.today()

    # Preflight: keinerlei Remote-Änderungen, wenn etwas nicht stimmt
    for src in cfg.sources:
        if not Path(src.local_path).is_dir():
            return RunResult("failed", f"Quelle fehlt: {src.local_path}")
        if src.require_mount and not os.path.ismount(src.local_path):
            return RunResult("failed", f"Mount fehlt: {src.local_path}")
    if not client.check_session():
        return RunResult("failed", "Proton-Anmeldung abgelaufen — bitte neu anmelden.")

    work: list[tuple[Source, str, str]] = []
    scans: dict[str, dict[str, FileStat]] = {}
    for src in cfg.sources:
        local = scan_source(Path(src.local_path))
        scans[src.name] = local
        d = compute_diff(local, db.entries(src.name))
        work += [(src, "new", rp) for rp in d.new]
        work += [(src, "changed", rp) for rp in d.changed]
        work += [(src, "deleted", rp) for rp in d.deleted]

    result = RunResult()
    arch_root = archive_dir(cfg.archive_root, today)
    total = len(work)
    log.info("Lauf startet: %d Aufgabe(n)", total)

    for done, (src, kind, rp) in enumerate(work, start=1):
        if on_progress:
            on_progress(Progress(total, done - 1, f"{src.name}/{rp}"))
        remote_file = _remote_path(cfg.remote_root, src, rp)
        arch_target_dir = _remote_path(arch_root, src, rp).rsplit("/", 1)[0]
        try:
            moved = False
            if kind in ("changed", "deleted"):
                moved = _archive(client, remote_file, arch_target_dir, kind, log)
            if kind == "deleted":
                if not moved:
                    try:
                        _with_retries(lambda: client.delete(remote_file), log, remote_file)
                    except NotFoundError:
                        pass  # remote schon weg — Ziel erreicht
                db.remove_file(src.name, rp)
                result.deleted += 1
                log.info("Gelöscht (archiviert): %s", remote_file)
            else:
                local_file = Path(src.local_path) / rp
                remote_dir = remote_file.rsplit("/", 1)[0]
                _with_retries(lambda: client.upload(local_file, remote_dir), log, rp)
                db.upsert_file(src.name, rp, scans[src.name][rp])
                setattr(result, kind, getattr(result, kind) + 1)
                log.info("Hochgeladen (%s): %s", kind, remote_file)
        except AuthError:
            result.status = "failed"
            result.message = "Proton-Anmeldung während des Laufs abgelaufen."
            return result
        except ProtonError as exc:
            log.error("Dauerhaft fehlgeschlagen: %s (%s)", rp, exc)
            result.failed += 1

    if on_progress:
        on_progress(Progress(total, total, ""))

    _cleanup_archive(cfg, client, today, log)

    if result.failed:
        result.status = "ok_with_errors"
        result.message = (
            f"{result.failed} Datei(en) fehlgeschlagen — nächster Lauf versucht es erneut."
        )
    return result


def _remote_path(root: str, src: Source, relpath: str) -> str:
    return "/".join([root.rstrip("/"), src.remote_path.strip("/"), relpath])


def _with_retries(fn: Callable[[], None], log: logging.Logger, desc: str) -> None:
    last: ProtonError | None = None
    for attempt in range(1, RETRIES + 1):
        try:
            fn()
            return
        except (AuthError, UnsupportedOperation, NotFoundError):
            raise
        except ProtonError as exc:
            last = exc
            log.warning("Versuch %d/%d für %s fehlgeschlagen: %s", attempt, RETRIES, desc, exc)
            time.sleep(min(RETRY_SLEEP * attempt, 10))
    raise last


def _archive(
    client: ProtonClient,
    remote_file: str,
    archive_target_dir: str,
    kind: str,
    log: logging.Logger,
) -> bool:
    """Sichert die Remote-Datei ins Archiv. True, wenn das Original dabei entfernt wurde."""
    try:
        _with_retries(lambda: client.move(remote_file, archive_target_dir), log, remote_file)
        return True
    except UnsupportedOperation:
        pass  # CLI kann kein move — Fallback unten
    except (NotFoundError, ProtonError) as exc:
        log.warning("Archivieren übersprungen für %s: %s", remote_file, exc)
        return False
    if kind == "deleted":
        # Fallback laut Spec: herunterladen, ins Archiv hochladen; Original löscht der Aufrufer
        try:
            with tempfile.TemporaryDirectory() as td:
                client.download(remote_file, Path(td))
                files = list(Path(td).iterdir())
                if files:
                    client.upload(files[0], archive_target_dir)
        except ProtonError as exc:
            log.warning("Fallback-Archivierung fehlgeschlagen für %s: %s", remote_file, exc)
    # kind == "changed": Ohne move ist kein Archiv möglich — Upload überschreibt direkt
    return False


def _cleanup_archive(
    cfg: Config, client: ProtonClient, today: date, log: logging.Logger
) -> None:
    cutoff = today - timedelta(days=cfg.archive_keep_days)
    try:
        for entry in client.list(cfg.archive_root):
            if not entry.is_dir:
                continue
            try:
                day = date.fromisoformat(entry.name)
            except ValueError:
                continue
            if day < cutoff:
                client.delete(entry.path)
                log.info("Altes Archiv gelöscht: %s", entry.path)
    except ProtonError as exc:
        log.warning("Archiv-Aufräumen übersprungen: %s", exc)
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_engine.py -v`
Expected: alle PASS (12 Tests)

- [ ] **Step 5: Gesamte Suite prüfen und committen**

Run: `uv run pytest -q`
Expected: alle PASS

```bash
git add protonback/engine.py tests/test_engine.py
git commit -m "feat: Backup-Engine (Preflight, Diff, Archiv, Retries, Retention)"
```

---

### Task 8: CLI-Einstieg `protonback run` (Logging, Lock, notify-send)

**Files:**
- Create: `protonback/__main__.py`
- Test: `tests/test_main.py`

**Interfaces:**
- Consumes: `config.load/state_dir` (Task 3), `Database`, `RunLock`, `AlreadyRunning` (Task 4), `run_backup` (Task 7), `ProtonClient` (Task 6).
- Produces: `main(argv=None) -> int` (Script-Entry aus Task 1); `protonback run` = headless Lauf mit Log-Datei `logs/run-<ts>.log`, Exit 0 bei „ok", sonst 1; `protonback` ohne Argument / `protonback tui` startet die TUI (Import erst in Task 10 vorhanden — bis dahin bricht nur der tui-Pfad, der run-Pfad muss funktionieren).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_main.py`:

```python
import json
from pathlib import Path

import pytest

import protonback.__main__ as main_mod

FAKE = str(Path(__file__).parent / "fakes" / "proton-drive")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))
    state = tmp_path / "remote.json"
    state.write_text(json.dumps({"logged_in": True, "files": {}}))
    monkeypatch.setenv("FAKE_REMOTE", str(state))
    # echte CLI durch Fake ersetzen
    monkeypatch.setattr(main_mod, "ProtonClient", lambda: main_mod._real_client(FAKE))
    return tmp_path, state


def write_config(tmp_path, src_dir):
    from protonback import config
    from protonback.config import Config, Source
    cfg = Config(
        remote_root="/backup/nas",
        archive_root="/backup/archive",
        sources=[Source("docs", str(src_dir), "docs", require_mount=False)],
    )
    config.save(cfg)
    return cfg


def test_run_without_config_returns_error(env, capsys):
    assert main_mod.main(["run"]) == 1
    assert "Keine Quellen" in capsys.readouterr().err


def test_run_uploads_and_records_run(env):
    tmp_path, state = env
    src = tmp_path / "quelle"
    src.mkdir()
    (src / "a.txt").write_text("hi")
    write_config(tmp_path, src)
    assert main_mod.main(["run"]) == 0
    files = json.loads(state.read_text())["files"]
    assert "/backup/nas/docs/a.txt" in files
    from protonback import config
    from protonback.db import Database
    db = Database(config.state_dir() / "index.sqlite")
    runs = db.last_runs()
    assert runs[0].status == "ok"
    assert runs[0].new_count == 1
    assert Path(runs[0].log_path).exists()


def test_run_failed_returns_exit_1(env):
    tmp_path, state = env
    src = tmp_path / "quelle"
    src.mkdir()
    write_config(tmp_path, src)
    state.write_text(json.dumps({"logged_in": False, "files": {}}))
    assert main_mod.main(["run"]) == 1
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_main.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.__main__`)

- [ ] **Step 3: Implementierung**

`protonback/__main__.py`:

```python
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from datetime import datetime

from protonback import config
from protonback.db import AlreadyRunning, Database, RunLock
from protonback.engine import run_backup
from protonback.proton import ProtonClient as _RealProtonClient


def _real_client(binary: str = "proton-drive") -> _RealProtonClient:
    return _RealProtonClient(binary=binary)


def ProtonClient() -> _RealProtonClient:  # in Tests monkeypatch-bar
    return _real_client()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="protonback", description="NAS→Proton-Drive-Backup mit Terminal-UI"
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="Backup jetzt ausführen (headless, für systemd)")
    sub.add_parser("tui", help="Terminal-Oberfläche starten (Standard)")
    args = parser.parse_args(argv)
    if args.command == "run":
        return run_command()
    from protonback.tui.app import ProtonbackApp

    ProtonbackApp().run()
    return 0


def run_command() -> int:
    cfg = config.load()
    if not cfg.sources:
        print("Keine Quellen konfiguriert — erst `protonback tui` ausführen.", file=sys.stderr)
        return 1
    state = config.state_dir()
    logs = state / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"

    log = logging.getLogger("protonback")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for handler in (logging.FileHandler(log_path), logging.StreamHandler(sys.stderr)):
        handler.setFormatter(fmt)
        log.addHandler(handler)

    db = Database(state / "index.sqlite")
    try:
        with RunLock(state / "run.lock"):
            run_id = db.start_run(str(log_path))
            result = run_backup(cfg, db, ProtonClient(), log)
            db.finish_run(
                run_id,
                result.status,
                new=result.new,
                changed=result.changed,
                deleted=result.deleted,
                failed=result.failed,
                message=result.message,
            )
    except AlreadyRunning:
        print("Ein Backup-Lauf ist bereits aktiv.", file=sys.stderr)
        return 1

    log.info(
        "Lauf beendet: %s (%d neu, %d geändert, %d gelöscht, %d fehlgeschlagen)",
        result.status, result.new, result.changed, result.deleted, result.failed,
    )
    if result.status != "ok":
        _notify("protonback", f"Backup: {result.status} — {result.message}")
    return 0 if result.status == "ok" else 1


def _notify(title: str, body: str) -> None:
    try:
        subprocess.run(
            ["notify-send", "--app-name=protonback", title, body],
            check=False, timeout=10,
        )
    except OSError:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_main.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/__main__.py tests/test_main.py
git commit -m "feat: headless CLI-Einstieg protonback run"
```

---

### Task 9: scheduler.py (systemd-User-Units)

**Files:**
- Create: `protonback/scheduler.py`
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Produces: `systemd_dir() -> Path` (Override via `PROTONBACK_SYSTEMD_DIR`), `write_units(schedule: str, exec_start: str | None = None) -> tuple[Path, Path]`, `install(schedule: str) -> None` (schreibt Units + `systemctl --user daemon-reload` + `enable --now protonback.timer`; wirft `subprocess.CalledProcessError` bei systemctl-Fehler — Aufrufer fängt das).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_scheduler.py`:

```python
import pytest

from protonback import scheduler


@pytest.fixture(autouse=True)
def isolated_systemd(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_SYSTEMD_DIR", str(tmp_path / "systemd"))
    return tmp_path


def test_write_units_creates_service_and_timer(tmp_path):
    service, timer = scheduler.write_units("*-*-* 03:00:00", exec_start="/usr/bin/protonback run")
    assert service.name == "protonback.service"
    assert timer.name == "protonback.timer"
    assert "ExecStart=/usr/bin/protonback run" in service.read_text()
    timer_text = timer.read_text()
    assert "OnCalendar=*-*-* 03:00:00" in timer_text
    assert "Persistent=true" in timer_text
    assert "WantedBy=timers.target" in timer_text


def test_default_exec_start_falls_back_to_module(monkeypatch):
    monkeypatch.setattr(scheduler.shutil, "which", lambda _: None)
    assert scheduler.default_exec_start().endswith("-m protonback run")
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_scheduler.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.scheduler`)

- [ ] **Step 3: Implementierung**

`protonback/scheduler.py`:

```python
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SERVICE_TEMPLATE = """[Unit]
Description=protonback Backup-Lauf

[Service]
Type=oneshot
ExecStart={exec_start}
"""

TIMER_TEMPLATE = """[Unit]
Description=protonback Zeitplan

[Timer]
OnCalendar={schedule}
Persistent=true

[Install]
WantedBy=timers.target
"""


def systemd_dir() -> Path:
    default = Path.home() / ".config" / "systemd" / "user"
    return Path(os.environ.get("PROTONBACK_SYSTEMD_DIR", str(default)))


def default_exec_start() -> str:
    binary = shutil.which("protonback")
    if binary:
        return f"{binary} run"
    return f"{sys.executable} -m protonback run"


def write_units(schedule: str, exec_start: str | None = None) -> tuple[Path, Path]:
    d = systemd_dir()
    d.mkdir(parents=True, exist_ok=True)
    service = d / "protonback.service"
    timer = d / "protonback.timer"
    service.write_text(SERVICE_TEMPLATE.format(exec_start=exec_start or default_exec_start()))
    timer.write_text(TIMER_TEMPLATE.format(schedule=schedule))
    return service, timer


def install(schedule: str) -> None:
    write_units(schedule)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "protonback.timer"], check=True)
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_scheduler.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/scheduler.py tests/test_scheduler.py
git commit -m "feat: systemd-User-Timer-Verwaltung"
```

---

### Task 10: TUI-Grundgerüst + Übersicht-Tab

**Files:**
- Create: `protonback/tui/__init__.py` (leer)
- Create: `protonback/tui/app.py`
- Create: `protonback/tui/overview.py`
- Create: `protonback/tui/runview.py` (Minimalversion; Live-Logik folgt in Task 12)
- Create: `protonback/tui/sources.py` (Platzhalter-Panel; Inhalt folgt in Task 11)
- Create: `protonback/tui/restore.py` (Platzhalter-Panel; Inhalt folgt in Task 13)
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `config`, `Database`, `ProtonClient`, `run_backup`, `RunLock`/`AlreadyRunning`, `Progress`.
- Produces: `ProtonbackApp(client=None)` mit Attributen `cfg`, `db`, `client` (Panels greifen via `self.app` darauf zu); App-Bindings `q`=Beenden, `b`=Backup, `l`=Login; `OverviewPanel.refresh_data()`; `RunPanel.start_run(log_path)`, `RunPanel.update_progress(p: Progress)` (Task 12 füllt sie); Tab-IDs `tab-overview`, `tab-sources`, `tab-run`, `tab-restore`.

- [ ] **Step 1: Failing Smoke-Tests schreiben**

`tests/test_tui.py`:

```python
import pytest

from protonback.tui.app import ProtonbackApp


class StubClient:
    binary = "proton-drive"

    def check_session(self):
        return True

    def list(self, path):
        return []


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PROTONBACK_SYSTEMD_DIR", str(tmp_path / "systemd"))


async def test_app_shows_four_tabs():
    app = ProtonbackApp(client=StubClient())
    async with app.run_test():
        from textual.widgets import TabPane
        ids = [pane.id for pane in app.query(TabPane)]
        assert ids == ["tab-overview", "tab-sources", "tab-run", "tab-restore"]


async def test_overview_status_line_appears():
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        from textual.widgets import Static
        status = app.query_one("#status-line", Static)
        assert "Angemeldet" in str(status.renderable)
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_tui.py -v`
Expected: FAIL (`ModuleNotFoundError: protonback.tui`)

- [ ] **Step 3: Implementierung**

`protonback/tui/__init__.py`: leer anlegen.

`protonback/tui/sources.py` (Platzhalter, Task 11 ersetzt ihn):

```python
from __future__ import annotations

from textual.containers import Vertical


class SourcesPanel(Vertical):
    pass
```

`protonback/tui/restore.py` (Platzhalter, Task 13 ersetzt ihn):

```python
from __future__ import annotations

from textual.containers import Vertical


class RestorePanel(Vertical):
    pass
```

`protonback/tui/runview.py` (Minimalversion, Task 12 ersetzt sie):

```python
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Label

from protonback.engine import Progress


class RunPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Label("Kein Lauf aktiv.", id="run-label")

    def start_run(self, log_path: str) -> None:
        self.query_one("#run-label", Label).update("Backup läuft …")

    def update_progress(self, p: Progress) -> None:
        pass
```

`protonback/tui/overview.py`:

```python
from __future__ import annotations

import os
import shutil

from textual import work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable, Static


class OverviewPanel(Vertical):
    BINDINGS = [("r", "refresh", "Aktualisieren")]

    def compose(self) -> ComposeResult:
        yield Static("Status wird geprüft …", id="status-line")
        yield DataTable(id="runs-table")

    def on_mount(self) -> None:
        table = self.query_one("#runs-table", DataTable)
        table.add_columns("Start", "Status", "Neu", "Geändert", "Gelöscht", "Fehler", "Hinweis")
        table.cursor_type = "row"
        self.refresh_data()
        self.check_status_worker()

    def refresh_data(self) -> None:
        table = self.query_one("#runs-table", DataTable)
        table.clear()
        for row in self.app.db.last_runs():
            table.add_row(
                row.started_at, row.status, str(row.new_count),
                str(row.changed_count), str(row.deleted_count),
                str(row.failed_count), row.message,
            )

    def action_refresh(self) -> None:
        self.refresh_data()
        self.check_status_worker()

    @work(thread=True, exclusive=True, group="status")
    def check_status_worker(self) -> None:
        app = self.app
        if shutil.which(app.client.binary) is None and not os.path.exists(app.client.binary):
            text = "✘ proton-drive CLI nicht gefunden — bitte installieren (siehe README)."
        elif not app.client.check_session():
            text = "○ Nicht angemeldet — Taste L startet den Browser-Login."
        else:
            text = "● Angemeldet bei Proton Drive."
        missing = [
            s.local_path for s in app.cfg.sources
            if s.require_mount and not os.path.ismount(s.local_path)
        ]
        if missing:
            text += f"  ⚠ Mount fehlt: {', '.join(missing)}"
        if not app.cfg.sources:
            text += "  → Noch keine Quellen — im Tab „Quellen" einrichten."
        self.app.call_from_thread(
            self.query_one("#status-line", Static).update, text
        )
```

`protonback/tui/app.py`:

```python
from __future__ import annotations

import logging
import subprocess
from datetime import datetime

from textual import work
from textual.app import App, ComposeResult
from textual.widgets import Footer, Header, TabbedContent, TabPane

from protonback import config
from protonback.db import AlreadyRunning, Database, RunLock
from protonback.engine import run_backup
from protonback.proton import ProtonClient
from protonback.tui.overview import OverviewPanel
from protonback.tui.restore import RestorePanel
from protonback.tui.runview import RunPanel
from protonback.tui.sources import SourcesPanel


class ProtonbackApp(App):
    TITLE = "protonback"
    BINDINGS = [
        ("q", "quit", "Beenden"),
        ("b", "backup", "Backup jetzt"),
        ("l", "login", "Proton-Login"),
    ]

    def __init__(self, client: ProtonClient | None = None):
        super().__init__()
        self.cfg = config.load()
        self.client = client or ProtonClient()
        state = config.state_dir()
        state.mkdir(parents=True, exist_ok=True)
        self.db = Database(state / "index.sqlite")

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent():
            with TabPane("Übersicht", id="tab-overview"):
                yield OverviewPanel()
            with TabPane("Quellen", id="tab-sources"):
                yield SourcesPanel()
            with TabPane("Lauf", id="tab-run"):
                yield RunPanel()
            with TabPane("Wiederherstellen", id="tab-restore"):
                yield RestorePanel()
        yield Footer()

    def action_login(self) -> None:
        subprocess.Popen([self.client.binary, "auth", "login"])
        self.notify("Browser-Login gestartet — danach in der Übersicht mit r aktualisieren.")

    def action_backup(self) -> None:
        if not self.cfg.sources:
            self.notify("Keine Quellen konfiguriert.", severity="warning")
            return
        self.run_backup_worker()

    @work(thread=True, exclusive=True, group="backup")
    def run_backup_worker(self) -> None:
        state = config.state_dir()
        logs = state / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
        log = logging.getLogger("protonback.tui")
        log.setLevel(logging.INFO)
        handler = logging.FileHandler(log_path)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        run_panel = self.query_one(RunPanel)
        try:
            with RunLock(state / "run.lock"):
                run_id = self.db.start_run(str(log_path))
                self.call_from_thread(run_panel.start_run, str(log_path))
                result = run_backup(
                    self.cfg, self.db, self.client, log,
                    on_progress=lambda p: self.call_from_thread(run_panel.update_progress, p),
                )
                self.db.finish_run(
                    run_id, result.status,
                    new=result.new, changed=result.changed,
                    deleted=result.deleted, failed=result.failed,
                    message=result.message,
                )
        except AlreadyRunning:
            self.call_from_thread(
                self.notify, "Ein Backup-Lauf ist bereits aktiv.", severity="warning"
            )
            return
        finally:
            log.removeHandler(handler)
            handler.close()
        self.call_from_thread(self.query_one(OverviewPanel).refresh_data)
        self.call_from_thread(self.notify, f"Backup beendet: {result.status}")
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_tui.py -v`
Expected: alle PASS. Danach `uv run pytest -q` → gesamte Suite PASS.

- [ ] **Step 5: Manueller Blick (optional, wenn TTY verfügbar)**

Run: `uv run protonback tui` — App öffnet mit 4 Tabs, `q` beendet.

- [ ] **Step 6: Commit**

```bash
git add protonback/tui/ tests/test_tui.py
git commit -m "feat: TUI-Grundgerüst mit Übersicht und Backup-Worker"
```

---

### Task 11: Quellen-Tab (Verwaltung, Zeitplan, Ordner-Auswahl)

**Files:**
- Modify: `protonback/tui/sources.py` (Platzhalter komplett ersetzen)
- Test: `tests/test_tui_sources.py`

**Interfaces:**
- Consumes: `config.save`, `scheduler.install`, `Source`, App-Attribute `cfg`.
- Produces: `SourcesPanel` mit Tabelle `#sources-table`, Buttons `#btn-add`, `#btn-remove`, `#btn-save`, Inputs `#schedule-input`, `#keep-input`; `AddSourceScreen(ModalScreen[Source | None])` mit DirectoryTree `#dir-tree`, Inputs `#source-name`, `#source-remote`, Buttons `#add-ok`, `#add-cancel`.

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_tui_sources.py`:

```python
import pytest

from protonback import config
from protonback.config import Source
from protonback.tui.app import ProtonbackApp


class StubClient:
    binary = "proton-drive"

    def check_session(self):
        return True

    def list(self, path):
        return []


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PROTONBACK_SYSTEMD_DIR", str(tmp_path / "systemd"))


async def test_sources_table_shows_configured_sources(tmp_path):
    cfg = config.Config(sources=[Source("docs", "/mnt/nas/docs", "docs", require_mount=False)])
    config.save(cfg)
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import DataTable
        table = app.query_one("#sources-table", DataTable)
        assert table.row_count == 1


async def test_save_persists_schedule_and_retention(tmp_path, monkeypatch):
    from protonback import scheduler
    installed = []
    monkeypatch.setattr(scheduler, "install", lambda s: installed.append(s))
    cfg = config.Config(sources=[Source("docs", "/mnt/nas/docs", "docs", require_mount=False)])
    config.save(cfg)
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        await pilot.pause()
        from textual.widgets import Input
        app.query_one("#schedule-input", Input).value = "*-*-* 04:30:00"
        app.query_one("#keep-input", Input).value = "14"
        from textual.widgets import Button
        await pilot.click("#btn-save")
        await pilot.pause()
    loaded = config.load()
    assert loaded.schedule == "*-*-* 04:30:00"
    assert loaded.archive_keep_days == 14
    assert installed == ["*-*-* 04:30:00"]
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_tui_sources.py -v`
Expected: FAIL (`NoMatches: #sources-table` — Platzhalter-Panel ist leer)

- [ ] **Step 3: Implementierung**

`protonback/tui/sources.py` (vollständiger neuer Inhalt):

```python
from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, DirectoryTree, Input, Label

from protonback import config, scheduler
from protonback.config import Source


class AddSourceScreen(ModalScreen["Source | None"]):
    """Ordner wählen und als Quelle benennen."""

    def compose(self) -> ComposeResult:
        with Vertical(id="add-source-dialog"):
            yield Label("Ordner auswählen (NAS-Mount):")
            yield DirectoryTree("/", id="dir-tree")
            yield Input(placeholder="Name (z. B. fotos)", id="source-name")
            yield Input(placeholder="Remote-Unterordner (leer = Name)", id="source-remote")
            with Horizontal():
                yield Button("Hinzufügen", variant="primary", id="add-ok")
                yield Button("Abbrechen", id="add-cancel")

    def on_mount(self) -> None:
        self._selected: str | None = None

    @on(DirectoryTree.DirectorySelected)
    def _dir_selected(self, event: DirectoryTree.DirectorySelected) -> None:
        self._selected = str(event.path)

    @on(Button.Pressed, "#add-ok")
    def _ok(self) -> None:
        name = self.query_one("#source-name", Input).value.strip()
        if not self._selected or not name:
            self.app.notify("Bitte Ordner wählen und Namen angeben.", severity="warning")
            return
        remote = self.query_one("#source-remote", Input).value.strip() or name
        self.dismiss(Source(name=name, local_path=self._selected, remote_path=remote))

    @on(Button.Pressed, "#add-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)


class SourcesPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield DataTable(id="sources-table")
        with Horizontal():
            yield Button("Quelle hinzufügen", id="btn-add")
            yield Button("Markierte entfernen", id="btn-remove")
        yield Label("Zeitplan (systemd OnCalendar, z. B. *-*-* 03:00:00):")
        yield Input(id="schedule-input")
        yield Label("Archiv-Aufbewahrung (Tage):")
        yield Input(id="keep-input")
        yield Button("Speichern & Timer aktualisieren", variant="primary", id="btn-save")

    def on_mount(self) -> None:
        table = self.query_one("#sources-table", DataTable)
        table.add_columns("Name", "Lokaler Pfad", "Remote-Pfad")
        table.cursor_type = "row"
        self.query_one("#schedule-input", Input).value = self.app.cfg.schedule
        self.query_one("#keep-input", Input).value = str(self.app.cfg.archive_keep_days)
        self._reload()

    def _reload(self) -> None:
        table = self.query_one("#sources-table", DataTable)
        table.clear()
        for s in self.app.cfg.sources:
            table.add_row(s.name, s.local_path, s.remote_path)

    @on(Button.Pressed, "#btn-add")
    def _add(self) -> None:
        def done(source: Source | None) -> None:
            if source:
                self.app.cfg.sources.append(source)
                self._reload()

        self.app.push_screen(AddSourceScreen(), done)

    @on(Button.Pressed, "#btn-remove")
    def _remove(self) -> None:
        table = self.query_one("#sources-table", DataTable)
        if not self.app.cfg.sources or table.cursor_row is None:
            return
        del self.app.cfg.sources[table.cursor_row]
        self._reload()

    @on(Button.Pressed, "#btn-save")
    def _save(self) -> None:
        cfg = self.app.cfg
        cfg.schedule = self.query_one("#schedule-input", Input).value.strip() or cfg.schedule
        try:
            cfg.archive_keep_days = int(self.query_one("#keep-input", Input).value)
        except ValueError:
            self.app.notify("Aufbewahrung muss eine Zahl sein.", severity="error")
            return
        try:
            config.save(cfg)
        except ValueError as exc:
            self.app.notify(str(exc), severity="error")
            return
        try:
            scheduler.install(cfg.schedule)
            self.app.notify("Gespeichert — Timer aktiv.")
        except Exception as exc:
            self.app.notify(
                f"Config gespeichert, Timer-Installation fehlgeschlagen: {exc}",
                severity="warning",
            )
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_tui_sources.py tests/test_tui.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/tui/sources.py tests/test_tui_sources.py
git commit -m "feat: Quellen-Tab mit Ordnerwahl, Zeitplan und Timer-Installation"
```

---

### Task 12: Lauf-Tab (Live-Fortschritt + Log-Tail)

**Files:**
- Modify: `protonback/tui/runview.py` (Minimalversion komplett ersetzen)
- Test: `tests/test_tui_runview.py`

**Interfaces:**
- Consumes: `Progress` (Task 7); `ProtonbackApp.run_backup_worker` ruft `start_run(log_path)` und `update_progress(p)` bereits via `call_from_thread` auf (Task 10).
- Produces: `RunPanel` mit `#run-label` (Label), `#run-progress` (ProgressBar), `#run-log` (RichLog); `start_run` setzt Log-Tail-Intervall (1 s) auf, `update_progress` aktualisiert Balken und Label.

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_tui_runview.py`:

```python
import pytest

from protonback.engine import Progress
from protonback.tui.app import ProtonbackApp
from protonback.tui.runview import RunPanel


class StubClient:
    binary = "proton-drive"

    def check_session(self):
        return True

    def list(self, path):
        return []


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PROTONBACK_SYSTEMD_DIR", str(tmp_path / "systemd"))


async def test_progress_updates_label_and_bar(tmp_path):
    log_file = tmp_path / "run.log"
    log_file.write_text("erste zeile\n")
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        panel = app.query_one(RunPanel)
        panel.start_run(str(log_file))
        panel.update_progress(Progress(total=5, done=2, current="docs/a.txt"))
        await pilot.pause()
        from textual.widgets import Label, ProgressBar
        label = app.query_one("#run-label", Label)
        assert "docs/a.txt" in str(label.renderable)
        bar = app.query_one("#run-progress", ProgressBar)
        assert bar.progress == 2


async def test_finished_run_shows_done(tmp_path):
    log_file = tmp_path / "run.log"
    log_file.write_text("")
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        panel = app.query_one(RunPanel)
        panel.start_run(str(log_file))
        panel.update_progress(Progress(total=3, done=3, current=""))
        await pilot.pause()
        from textual.widgets import Label
        label = app.query_one("#run-label", Label)
        assert "abgeschlossen" in str(label.renderable)
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_tui_runview.py -v`
Expected: FAIL (`NoMatches: #run-progress`)

- [ ] **Step 3: Implementierung**

`protonback/tui/runview.py` (vollständiger neuer Inhalt):

```python
from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Label, ProgressBar, RichLog

from protonback.engine import Progress


class RunPanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Label("Kein Lauf aktiv.", id="run-label")
        yield ProgressBar(id="run-progress", total=1, show_eta=False)
        yield RichLog(id="run-log", wrap=True, highlight=False, markup=False)

    def start_run(self, log_path: str) -> None:
        self._log_path = Path(log_path)
        self._log_pos = 0
        if getattr(self, "_timer", None):
            self._timer.stop()
        self._timer = self.set_interval(1.0, self._tail_log)
        self.query_one("#run-label", Label).update("Backup läuft …")
        self.query_one("#run-log", RichLog).clear()

    def update_progress(self, p: Progress) -> None:
        bar = self.query_one("#run-progress", ProgressBar)
        bar.update(total=max(p.total, 1), progress=p.done)
        label = self.query_one("#run-label", Label)
        if p.total and p.done < p.total:
            label.update(f"Datei {p.done + 1} von {p.total}: {p.current}")
        elif p.total:
            label.update("Lauf abgeschlossen.")
        else:
            label.update("Nichts zu tun — alles aktuell.")
        self._tail_log()

    def _tail_log(self) -> None:
        log_path = getattr(self, "_log_path", None)
        if not log_path or not log_path.exists():
            return
        text = log_path.read_text()
        new = text[self._log_pos:]
        self._log_pos = len(text)
        if new:
            self.query_one("#run-log", RichLog).write(new.rstrip("\n"))
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_tui_runview.py tests/test_tui.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/tui/runview.py tests/test_tui_runview.py
git commit -m "feat: Lauf-Tab mit Live-Fortschritt und Log-Tail"
```

---

### Task 13: Wiederherstellen-Tab

**Files:**
- Modify: `protonback/tui/restore.py` (Platzhalter komplett ersetzen)
- Test: `tests/test_tui_restore.py`

**Interfaces:**
- Consumes: `app.db.entries(source)`, `app.cfg` (remote_root, sources), `app.client.download(remote, dest)`.
- Produces: `RestorePanel` mit Tree `#restore-tree`, Label `#restore-selected`, Input `#restore-dest`, Button `#btn-restore`; `rebuild_tree()` baut den Baum aus dem Index (Blätter tragen den vollen Remote-Pfad als `data`).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_tui_restore.py`:

```python
import pytest

from protonback import config
from protonback.config import Config, Source
from protonback.db import Database
from protonback.diff import FileStat
from protonback.tui.app import ProtonbackApp


class StubClient:
    binary = "proton-drive"

    def __init__(self):
        self.downloads = []

    def check_session(self):
        return True

    def list(self, path):
        return []

    def download(self, remote, dest):
        self.downloads.append((remote, str(dest)))


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROTONBACK_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PROTONBACK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PROTONBACK_SYSTEMD_DIR", str(tmp_path / "systemd"))


async def test_tree_contains_indexed_files(tmp_path):
    cfg = Config(sources=[Source("docs", "/mnt/x", "docs", require_mount=False)])
    config.save(cfg)
    db = Database(config.state_dir() / "index.sqlite")
    db.upsert_file("docs", "sub/brief.txt", FileStat(1, 1))
    app = ProtonbackApp(client=StubClient())
    async with app.run_test() as pilot:
        await pilot.pause()
        from protonback.tui.restore import RestorePanel
        panel = app.query_one(RestorePanel)
        labels = []

        def collect(node):
            labels.append(str(node.label))
            for child in node.children:
                collect(child)

        from textual.widgets import Tree
        collect(app.query_one("#restore-tree", Tree).root)
        assert "docs" in labels
        assert "sub" in labels
        assert "brief.txt" in labels


async def test_download_uses_selected_leaf(tmp_path):
    cfg = Config(sources=[Source("docs", "/mnt/x", "docs", require_mount=False)])
    config.save(cfg)
    db = Database(config.state_dir() / "index.sqlite")
    db.upsert_file("docs", "brief.txt", FileStat(1, 1))
    client = StubClient()
    app = ProtonbackApp(client=client)
    async with app.run_test() as pilot:
        await pilot.pause()
        from protonback.tui.restore import RestorePanel
        panel = app.query_one(RestorePanel)
        panel._remote = "/backup/nas/docs/brief.txt"
        from textual.widgets import Input
        app.query_one("#restore-dest", Input).value = str(tmp_path / "restore")
        await pilot.click("#btn-restore")
        await app.workers.wait_for_complete()
        assert client.downloads == [
            ("/backup/nas/docs/brief.txt", str(tmp_path / "restore"))
        ]
```

- [ ] **Step 2: Tests laufen lassen — müssen fehlschlagen**

Run: `uv run pytest tests/test_tui_restore.py -v`
Expected: FAIL (`NoMatches: #restore-tree`)

- [ ] **Step 3: Implementierung**

`protonback/tui/restore.py` (vollständiger neuer Inhalt):

```python
from __future__ import annotations

from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Input, Label, Tree


class RestorePanel(Vertical):
    def compose(self) -> ComposeResult:
        yield Tree("Proton Drive", id="restore-tree")
        yield Label("Keine Datei gewählt.", id="restore-selected")
        with Horizontal():
            yield Input(placeholder="Zielordner, z. B. ~/restore", id="restore-dest")
            yield Button("Herunterladen", variant="primary", id="btn-restore")

    def on_mount(self) -> None:
        self.rebuild_tree()

    def rebuild_tree(self) -> None:
        tree = self.query_one("#restore-tree", Tree)
        tree.clear()
        tree.root.expand()
        app = self.app
        for src in app.cfg.sources:
            src_node = tree.root.add(src.name, expand=True)
            base = f"{app.cfg.remote_root.rstrip('/')}/{src.remote_path.strip('/')}"
            dirs = {"": src_node}
            for relpath in sorted(app.db.entries(src.name)):
                parts = relpath.split("/")
                parent_key = ""
                for part in parts[:-1]:
                    key = f"{parent_key}/{part}".lstrip("/")
                    if key not in dirs:
                        dirs[key] = dirs[parent_key].add(part, expand=True)
                    parent_key = key
                dirs[parent_key].add_leaf(parts[-1], data=f"{base}/{relpath}")

    @on(Tree.NodeSelected)
    def _selected(self, event: Tree.NodeSelected) -> None:
        if event.node.data:
            self._remote = str(event.node.data)
            self.query_one("#restore-selected", Label).update(self._remote)

    @on(Button.Pressed, "#btn-restore")
    def _restore(self) -> None:
        remote = getattr(self, "_remote", None)
        dest = self.query_one("#restore-dest", Input).value.strip()
        if not remote or not dest:
            self.app.notify("Bitte Datei im Baum und Zielordner wählen.", severity="warning")
            return
        self.download_worker(remote, Path(dest).expanduser())

    @work(thread=True)
    def download_worker(self, remote: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        try:
            self.app.client.download(remote, dest)
        except Exception as exc:
            self.app.call_from_thread(
                self.app.notify, f"Download fehlgeschlagen: {exc}", severity="error"
            )
            return
        self.app.call_from_thread(self.app.notify, f"Wiederhergestellt nach {dest}")
```

- [ ] **Step 4: Tests laufen lassen — müssen bestehen**

Run: `uv run pytest tests/test_tui_restore.py -v && uv run pytest -q`
Expected: alle PASS (gesamte Suite)

- [ ] **Step 5: Commit**

```bash
git add protonback/tui/restore.py tests/test_tui_restore.py
git commit -m "feat: Wiederherstellen-Tab mit Index-Baum und Download"
```

---

### Task 14: README + End-to-End-Verifikation mit echtem Konto

**Files:**
- Create: `README.md`
- Modify: `docs/proton-cli-findings.md` (Status-Spalten aktualisieren)

**Interfaces:**
- Consumes: alles Vorherige.
- Produces: Installations-/Bedienungsanleitung; verifizierter Erstlauf gegen das echte Proton-Konto (nur mit Zustimmung des Nutzers, kleiner Testordner).

- [ ] **Step 1: README schreiben**

`README.md`:

```markdown
# protonback

NAS→Proton-Drive-Backup mit Terminal-UI (Mirror + datiertes Archiv).

## Voraussetzungen

- Linux-Desktop mit gemounteten NAS-Shares (SMB/NFS, z. B. via /etc/fstab)
- [Proton Drive CLI](https://proton.me/blog/proton-drive-cli) (`proton-drive` im PATH)
- [uv](https://docs.astral.sh/uv/)

## Installation

    cd nas-backup
    uv tool install .

## Erste Schritte

1. `protonback` starten (öffnet die TUI).
2. Übersicht zeigt den Anmeldestatus — Taste `l` startet den Browser-Login.
3. Tab „Quellen": NAS-Ordner hinzufügen, Zeitplan setzen, „Speichern & Timer
   aktualisieren" (richtet den systemd-User-Timer ein).
4. Taste `b`: erstes Backup manuell starten; Fortschritt im Tab „Lauf".

## Headless

`protonback run` führt ein Backup ohne UI aus (macht der systemd-Timer
automatisch). Verpasste Läufe werden nachgeholt (`Persistent=true`).
Damit der Timer auch ohne offene Sitzung läuft: `loginctl enable-linger $USER`.

## Wiederherstellen

Tab „Wiederherstellen": Datei im Baum wählen, Zielordner angeben, „Herunterladen".

## Grenzen

- Proton Drive kennt kein Chunking/Deduplizieren — große Dateien werden bei
  jeder Änderung komplett neu hochgeladen.
- Der Browser-Login muss auf diesem Desktop erfolgen (Proton speichert die
  Session im System-Schlüsselbund).
```

- [ ] **Step 2: Reale CLI-Syntax abgleichen**

Falls Task 2 mit Status „offen" endete: jetzt gemeinsam mit dem Nutzer die echte `proton-drive`-CLI installieren, `--help`-Ausgaben gegen `docs/proton-cli-findings.md` halten und bei Abweichungen NUR die Argumentlisten in `protonback/proton.py` anpassen (`uv run pytest` muss danach weiter grün sein — ggf. Fake-CLI-Syntax mit anpassen, Fake und Wrapper müssen dasselbe Protokoll sprechen).

- [ ] **Step 3: End-to-End-Test mit echtem Konto (mit dem Nutzer)**

1. `proton-drive auth login` (Browser-Login durch den Nutzer).
2. Kleinen Testordner (~10 Dateien) als Quelle einrichten, `remote_root` z. B. auf `/backup/test` stellen.
3. `uv run protonback run` → Exit 0; Dateien in der Proton-Web-App sichtbar.
4. Eine Datei lokal ändern, erneut `uv run protonback run` → Archiv-Ordner `/backup/archive/<datum>/` enthält die alte Version.
5. In der TUI eine Datei wiederherstellen → Inhalt stimmt.
6. `systemctl --user list-timers | grep protonback` → Timer aktiv.
7. Ergebnisse (inkl. beobachteter Upload-Geschwindigkeit) im Findings-Dokument notieren.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/proton-cli-findings.md
git commit -m "docs: README und verifizierte CLI-Befunde"
```

---

## Self-Review (durchgeführt)

- **Spec-Abdeckung:** Mirror+Archiv (T7), Index/Resume (T4/T7), Preflight Mount+Session (T7), Retention (T7), Retries (T7), Lock (T4/T8), systemd `Persistent=true` (T9), notify-send (T8), TUI Übersicht/Quellen/Lauf/Wiederherstellen (T10–T13), Erst-Einrichtung als Status-Banner + Login-Taste statt separatem Wizard (T10 — bewusste YAGNI-Vereinfachung), CLI-Move-Verifikation + Fallback (T2/T6/T7), Log pro Lauf + Live-Tail (T8/T12).
- **Platzhalter:** keine — jeder Code-Schritt enthält vollständigen Code.
- **Typ-Konsistenz:** `FileStat` wird in T4 in `diff.py` definiert und von T5 unverändert übernommen; `RunPanel.start_run/update_progress` werden in T10 (Minimal) und T12 (voll) mit identischen Signaturen geführt; `ProtonClient`-Signaturen in T6 = Verwendung in T7/T10/T13.
