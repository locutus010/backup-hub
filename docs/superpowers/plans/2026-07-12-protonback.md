# protonback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `protonback` sichert NAS-Mounts automatisch auf Proton Drive (Mirror, Versionen, Archiv für Gelöschtes) und bekommt danach eine Textual-Oberfläche.

**Architecture:** Python-Paket in Schichten: `config`/`db`/`diff`/`proton` → `engine` (ein Lauf) → `runner` (Lock, Log, Historie) → `__main__` und `tui`. Die offizielle Proton-CLI läuft als Subprozess, nur `proton.py` kennt ihre Syntax.

**Tech Stack:** Python ≥ 3.12, uv, Textual (geprüft mit 8.2.8), tomli-w, pytest, pytest-asyncio, systemd-User-Units, `proton-drive` 0.9.0.

**Spec:** `docs/superpowers/specs/2026-07-12-protonback-design.md` · **CLI-Referenz:** `docs/proton-cli-findings.md`

**Überarbeitet 2026-12-23.** Die alte Fassung nutzte Optionen, die es in CLI 0.9.0 nicht mehr gibt, und konnte gelöschte Dateien ohne Archiv in den Papierkorb verschieben. Sie steht in der Git-Historie. Alle Tests unten liefen gegen einen Prototyp mit genau diesen Schnittstellen.

## Global Constraints

- Befehle laufen in `/home/locutus010/claude/nas-backup/`; das ist auch die Git-Repo-Wurzel (Zweig `main`).
- Runtime-Abhängigkeiten nur `textual` und `tomli-w`, dev nur `pytest` und `pytest-asyncio`.
- Pfade sind übersteuerbar: `PROTONBACK_CONFIG_DIR`, `PROTONBACK_STATE_DIR`, `PROTONBACK_SYSTEMD_DIR`, `PROTON_DRIVE_CLI`.
- Tests brauchen nie ein echtes Proton-Konto und kein systemd.
- UI-Texte, Logs und Fehlermeldungen auf Deutsch, Bezeichner auf Englisch.
- Schlägt Preflight oder Scan fehl, ändert der Lauf nichts in der Cloud.
- Was nicht archiviert werden konnte, bleibt in der Cloud und im Index. Es gibt keinen Ersatzweg über den Papierkorb.
- `filesystem empty-trash` und `filesystem delete` werden nie aufgerufen, auch nicht beim Testen.
- Conventional Commits, Betreff auf Deutsch, **ohne** `Co-Authored-By`.

## Review Focus

1. Ein Unterordner ist nicht lesbar: Abbruch statt „alles darin gelöscht" — `test_scan_source_raises_on_unreadable_folder`, `test_unreadable_folder_aborts` (Tasks 6, 8).
2. Das NAS verschwindet während des Scans: Abbruch ohne Änderung — `test_mount_lost_during_scan_aborts` (Task 8).
3. Archivieren schlägt fehl: Datei und Index bleiben, der nächste Lauf holt es nach — `test_failed_archiving_keeps_file_and_index` (Task 8).
4. Der Timer startet vor Netz oder Mount: sauberer Fehlschlag und neuer Versuch nach 10 Minuten — `test_expired_session_and_network_error_abort`, `test_write_units` (Tasks 8, 10).
5. Dieselbe Datei wird am selben Tag zweimal gelöscht: kein Namenskonflikt, weil jeder Lauf ein eigenes Archiv hat — `test_archive_dir_contains_time` (Task 6).

## Stand und Dateien

| Task | Inhalt | Stand |
|---|---|---|
| 1–5 | Gerüst, CLI-Befunde, `config.py`, `db.py`, `diff.py` | erledigt |
| **Etappe 1** | **Automatisches Backup** | |
| 6 | Fundament nachschärfen: sicherer Scan, Config-Prüfung | erledigt |
| 7 | `proton.py`, `tests/conftest.py`, `tests/fakes/proton-drive` | erledigt |
| 8 | `engine.py` | erledigt |
| 9 | `runner.py`, `__main__.py` | erledigt |
| 10 | `scheduler.py`, Befehl `timer` | erledigt |
| 11 | `README.md`, Test am echten Konto — **danach entscheidet der Nutzer über Etappe 2** | Test bestanden, Inbetriebnahme offen |
| **Etappe 2** | **Oberfläche** | |
| 12 | `tui/app.py`, `tui/overview.py` | offen |
| 13 | `tui/sources.py` | offen |
| 14 | `tui/runview.py` | offen |
| 15 | `tui/restore.py` | offen |

---

# Etappe 1: Automatisches Backup

### Task 6: Fundament nachschärfen

**Files:**
- Modify: `protonback/diff.py`, `protonback/config.py`, `protonback/db.py`
- Test: `tests/test_diff.py`, `tests/test_config.py`, `tests/test_db.py`

**Interfaces:**
- Produces: `scan_source(root: Path) -> dict[str, FileStat]` (wirft `OSError`, wenn ein Ordner nicht lesbar ist); `ARCHIVE_FORMAT = "%Y-%m-%d_%H-%M-%S"`; `archive_dir(archive_root: str, moment: datetime) -> str`; `config.validate(cfg: Config) -> None` (wirft `ValueError`); `Database.abort_stale_runs() -> int`.

- [ ] **Step 1: Failing Tests schreiben**

In `tests/test_diff.py` ersetzt `test_archive_dir_contains_time` den alten `test_archive_dir_format`; Importe: `datetime` statt `date`, dazu `pytest`.

```python
def test_scan_source_raises_on_unreadable_folder(tmp_path):
    (tmp_path / "ok.txt").write_text("x")
    locked = tmp_path / "zu"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            scan_source(tmp_path)
    finally:
        locked.chmod(0o755)


def test_archive_dir_contains_time():
    moment = datetime(2026, 12, 23, 3, 0, 5)
    assert archive_dir("/my-files/archiv/", moment) == "/my-files/archiv/2026-12-23_03-00-05"
```

In `tests/test_config.py` im vorhandenen `test_save_and_load_roundtrip` die Pfade `/b/nas` und `/b/archiv` durch `/my-files/b/nas` und `/my-files/b/archiv` ersetzen und ergänzen:

```python
@pytest.mark.parametrize("cfg, text", [
    (Config(remote_root="/backup/nas"), "unter /my-files/"),
    (Config(archive_keep_days=-1), "negativ"),
    (Config(sources=[Source("a", "/x", "fotos"), Source("b", "/y", "fotos/2026")]), "überschneiden"),
    (Config(remote_root="/my-files/b", archive_root="/my-files/b/fotos/archiv",
            sources=[Source("a", "/x", "fotos")]), "überschneiden"),
])
def test_validate_rejects_dangerous_config(cfg, text):
    with pytest.raises(ValueError, match=text):
        config.validate(cfg)
```

In `tests/test_db.py`:

```python
def test_abort_stale_runs_only_touches_running(tmp_path):
    db = Database(tmp_path / "index.sqlite")
    done, stale = db.start_run("a.log"), db.start_run("b.log")
    db.finish_run(done, "ok")
    assert db.abort_stale_runs() == 1
    assert {r.id: r.status for r in db.last_runs()} == {done: "ok", stale: "aborted"}
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_diff.py tests/test_config.py tests/test_db.py -v`
Expected: FAIL — der unlesbare Ordner wird stillschweigend übersprungen; `validate` und `abort_stale_runs` fehlen

- [ ] **Step 3: Implementieren**

- `scan_source`: `os.walk(root, onerror=…)`, wobei `onerror` die Ausnahme weiterwirft. Dateien per `lstat`, nur reguläre Dateien. Einzige geduldete Ausnahme ist `FileNotFoundError` bei einer einzelnen Datei (zwischen Auflisten und `lstat` gelöscht).
- `validate` prüft der Reihe nach: Namen eindeutig; Pflichtfelder gefüllt (beide Meldungen aus dem heutigen `save` übernehmen); `remote_root` und `archive_root` beginnen mit `/my-files/`; `archive_keep_days >= 0`; kein Cloud-Ziel (jede Quelle und `archive_root`) ist gleich einem anderen oder liegt darin. `save` ruft `validate` auf.
- `abort_stale_runs`: alle Läufe mit Status `running` auf `aborted` setzen, `finished_at` füllen, Meldung „Lauf wurde abgebrochen."; Rückgabe ist die Anzahl.

- [ ] **Step 4: Gesamte Suite laufen lassen**

Run: `uv run pytest -q`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback tests
git commit -m "fix: Unlesbare Ordner brechen den Scan ab, Config wird geprüft"
```

---

### Task 7: Proton-CLI-Wrapper und strenge Fake-CLI

**Files:**
- Create: `protonback/proton.py`, `tests/conftest.py`, `tests/fakes/proton-drive` (ausführbar)
- Test: `tests/test_proton.py`

**Interfaces:**
- Produces: `ProtonError`, `AuthError(ProtonError)`, `NotFoundError(ProtonError)`; `@dataclass RemoteEntry(name: str, path: str, is_dir: bool, size: int = 0)`; `default_binary() -> str`; `ProtonClient(binary: str | None = None)` mit `binary` und
  - `check_session() -> bool` (nur `AuthError` ergibt `False`, andere Fehler werden geworfen)
  - `list(remote_path: str) -> list[RemoteEntry]`, `exists(remote_path: str) -> bool`, `folder_size(remote_path: str) -> int`
  - `ensure_folder(remote_path: str) -> None`
  - `upload(local: Path, remote_dir: str) -> None`, `download(remote_path: str, local_dir: Path) -> None`
  - `move(remote_path: str, remote_dir: str) -> None`, `trash(remote_path: str) -> None`
- Test-Fixtures für alle weiteren Tasks: `remote` (`files`, `folders`, `patch(**values)`); `isolated_env` greift automatisch.

- [ ] **Step 1: Fake-CLI und Fixtures anlegen**

`tests/fakes/proton-drive`, danach `chmod +x tests/fakes/proton-drive`:

```python
#!/usr/bin/env python3
"""Fake der proton-drive CLI 0.9.0. Remote-Zustand als JSON in $FAKE_REMOTE.

{"logged_in": true,
 "fail": {"upload": 1},                       # die nächsten n Aufrufe schlagen fehl
 "folders": ["/my-files"],
 "files": {"/my-files/a.txt": ["alt", "neu"]}}  # Inhalt je Version, letzte = aktuell

Bewusst streng wie das Original: Zielordner müssen existieren, ein Upload ohne
Konfliktstrategie und ein Verschieben auf einen belegten Namen schlagen fehl.
"""
import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_REMOTE"])


def die(msg):
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def main():
    state = json.loads(STATE.read_text())
    folders, files = state["folders"], state["files"]
    group, cmd, *rest = sys.argv[1:]
    opts, pos = {}, []
    while rest:
        arg = rest.pop(0)
        if arg in ("-f", "-d"):
            opts[arg] = rest.pop(0)
        elif arg == "-j":
            opts[arg] = True
        elif arg.startswith("-"):
            die(f"Unknown option: {arg}")
        else:
            pos.append(arg)

    def save():
        STATE.write_text(json.dumps(state))

    def need(path, *kinds):
        if not any(path in kind for kind in kinds):
            die(f"Node not found: {path.rsplit('/', 1)[1]}")

    def node(path):
        name = {"ok": True, "value": path.rsplit("/", 1)[1]}
        if path in folders:
            return {"uid": path, "name": name, "type": "folder", "folder": {}}
        return {"uid": path, "name": name, "type": "file",
                "activeRevision": {"claimedSize": len(files[path][-1].encode())}}

    if not state.get("logged_in", True):
        die("You need to login first")
    if state.get("fail", {}).get(cmd, 0) > 0:
        state["fail"][cmd] -= 1
        save()
        die(f"{cmd} failed (simulated)")
    if group != "filesystem":
        die(f"Usage: unknown {group}")

    if cmd == "list":
        base = pos[0].rstrip("/")
        if base:
            need(base, folders)
        print(json.dumps([node(p) for p in sorted([*folders, *files])
                          if p.rsplit("/", 1)[0] == base]))
    elif cmd == "info":
        need(pos[0], folders, files)
        print(json.dumps(node(pos[0])))
    elif cmd == "size":
        need(pos[0], folders)
        print(json.dumps({"size": sum(len(v.encode()) for p, vs in files.items()
                                      if p.startswith(pos[0] + "/") for v in vs),
                          "numberOfDescendants": 0}))
    elif cmd == "create-folder":
        need(pos[0], folders)
        path = f"{pos[0]}/{pos[1]}"
        if path in folders or path in files:
            die("A file or folder with that name already exists")
        folders.append(path)
        save()
    elif cmd == "upload":
        *sources, parent = pos
        need(parent, folders)
        if opts.get("-f") != "create-new-revision" or opts.get("-d") != "merge":
            die("Interactive prompt: conflict strategy missing")
        for src in sources:
            content = Path(src).read_text()
            versions = files.setdefault(f"{parent}/{Path(src).name}", [])
            if not versions or versions[-1] != content:
                versions.append(content)
        save()
    elif cmd == "download":
        *sources, dest = pos
        for src in sources:
            need(src, files)
            (Path(dest) / src.rsplit("/", 1)[1]).write_text(files[src][-1])
    elif cmd == "move":
        *sources, parent = pos
        for src in sources:
            need(src, files)
        need(parent, folders)
        for src in sources:
            target = f"{parent}/{src.rsplit('/', 1)[1]}"
            if target in files:
                die("A file or folder with that name already exists")
            files[target] = files.pop(src)
        save()
    elif cmd == "trash":
        need(pos[0], folders, files)
        inside = lambda p: p == pos[0] or p.startswith(pos[0] + "/")
        state["folders"] = [p for p in folders if not inside(p)]
        state["files"] = {p: v for p, v in files.items() if not inside(p)}
        save()
    else:
        die(f"Usage: unknown {cmd}")


main()
```

`tests/conftest.py`:

```python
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
```

- [ ] **Step 2: Failing Tests schreiben**

`tests/test_proton.py`:

```python
import subprocess

import pytest

from protonback import proton
from protonback.proton import AuthError, NotFoundError, ProtonClient, ProtonError


def test_list_maps_real_json_schema(remote):
    remote.patch(folders=["/my-files", "/my-files/docs"], files={"/my-files/a.txt": ["hallo"]})
    entries = {e.name: e for e in ProtonClient().list("/my-files")}
    assert entries["a.txt"].path == "/my-files/a.txt"
    assert (entries["a.txt"].is_dir, entries["a.txt"].size) == (False, 5)
    assert entries["docs"].is_dir is True


def test_list_skips_undecryptable_names_and_escapes_slash(monkeypatch):
    client = ProtonClient()
    monkeypatch.setattr(client, "_run", lambda *a, **k:
                        '[{"name": {"ok": false}, "type": "file"},'
                        ' {"name": {"ok": true, "value": "a/b"}, "type": "folder"}]')
    assert [e.path for e in client.list("/my-files")] == ["/my-files/a\\/b"]


def test_ensure_folder_creates_all_levels_once(remote):
    client = ProtonClient()
    client.ensure_folder("/my-files/backup/nas/docs")
    client.ensure_folder("/my-files/backup/nas/docs")
    assert remote.folders == ["/my-files", "/my-files/backup", "/my-files/backup/nas",
                              "/my-files/backup/nas/docs"]


def test_upload_requires_folder_and_keeps_old_version(remote, tmp_path):
    local = tmp_path / "a.txt"
    local.write_text("alt")
    client = ProtonClient()
    with pytest.raises(NotFoundError):
        client.upload(local, "/my-files/fehlt")
    client.upload(local, "/my-files")
    local.write_text("neu")
    client.upload(local, "/my-files")
    assert remote.files == {"/my-files/a.txt": ["alt", "neu"]}


def test_move_download_trash_and_size(remote, tmp_path):
    remote.patch(folders=["/my-files", "/my-files/x"], files={"/my-files/a.txt": ["hallo"]})
    client = ProtonClient()
    client.move("/my-files/a.txt", "/my-files/x")
    client.download("/my-files/x/a.txt", tmp_path)
    assert (tmp_path / "a.txt").read_text() == "hallo"
    assert client.folder_size("/my-files/x") == 5
    client.trash("/my-files/x")
    assert remote.files == {}


def test_missing_session(remote):
    remote.patch(logged_in=False)
    assert ProtonClient().check_session() is False
    with pytest.raises(AuthError):
        ProtonClient().list("/my-files")


def test_missing_binary_and_timeout_become_proton_errors(remote, monkeypatch):
    with pytest.raises(ProtonError, match="nicht ausführbar"):
        ProtonClient("/nicht/da").list("/my-files")

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("proton-drive", 1)

    monkeypatch.setattr(proton.subprocess, "run", hang)
    with pytest.raises(ProtonError, match="Zeitüberschreitung"):
        ProtonClient().list("/my-files")


def test_default_binary_finds_local_bin_without_path(monkeypatch, tmp_path):
    monkeypatch.delenv("PROTON_DRIVE_CLI")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert proton.default_binary() == str(tmp_path / ".local/bin/proton-drive")
```

- [ ] **Step 3: Tests laufen lassen**

Run: `uv run pytest tests/test_proton.py -v`
Expected: FAIL — `ModuleNotFoundError: protonback.proton`

- [ ] **Step 4: `protonback/proton.py` implementieren**

| Methode | Argumente nach `proton-drive filesystem` |
|---|---|
| `check_session` | `list -j /` |
| `list` | `list -j PFAD` |
| `exists` | `info -j PFAD` |
| `folder_size` | `size -j PFAD` |
| `ensure_folder` | `create-folder ELTERN NAME` je fehlender Ebene |
| `upload` | `upload -f create-new-revision -d merge LOKAL ZIEL` |
| `download` | `download -f rename -d merge PFAD ZIEL` |
| `move` | `move PFAD ZIEL` |
| `trash` | `trash PFAD` |

- Jeder Aufruf mit `stdin=DEVNULL`, damit eine Rückfrage der CLI nie hängen bleibt. Timeout 300 s, bei Upload und Download 24 h.
- Fehlertext aus stderr, sonst stdout, klein verglichen: `need to login`, `not logged in`, `unauthorized`, `session expired` → `AuthError`; `node not found` → `NotFoundError`; alles andere → `ProtonError`. `OSError` beim Start → „proton-drive nicht ausführbar (…)", Timeout → „Zeitüberschreitung bei: …", kaputtes JSON → `ProtonError`.
- `list`: Einträge mit `name.ok == false` überspringen, `/` im Namen als `\/` in `path` maskieren, Größe aus `activeRevision.claimedSize`.
- `ensure_folder`: ab der Ebene unter `/my-files` prüfen und anlegen; bekannte Ordner pro Client merken, damit nicht jede Datei neu prüft.
- `default_binary`: `PROTON_DRIVE_CLI`, sonst `shutil.which`, sonst `~/.local/bin/proton-drive`.

- [ ] **Step 5: Tests laufen lassen**

Run: `uv run pytest tests/test_proton.py -v`
Expected: alle PASS

- [ ] **Step 6: Commit**

```bash
git add protonback/proton.py tests
git commit -m "feat: Proton-CLI-Wrapper für Version 0.9.0 mit strenger Fake-CLI"
```

---

### Task 8: Backup-Engine

> Umgesetzt mit fünf zusätzlichen Tests (Ausfall von Netz oder NAS im Lauf, Dateinamen ohne UTF-8, geänderter Cloud-Pfad, umbenannte Quelle). Nach dem Echttest kam der Upload in Gruppen dazu (`ProtonClient.upload_many`, `BATCH_FILES`, `BATCH_BYTES`). Maßgeblich ist `tests/test_engine.py`.

**Files:**
- Create: `protonback/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**
- Consumes: Tasks 6 und 7, `Database.entries/upsert_file/remove_file`, `compute_diff`.
- Produces: `RETRIES = 3`, `RETRY_SLEEP = 2.0`; `@dataclass Progress(total: int, done: int, current: str)`; `@dataclass RunResult(status="ok", message="", new=0, changed=0, deleted=0, failed=0)`, Status `ok | ok_with_errors | failed`; `remote_path(root: str, src: Source, relpath: str) -> str`; `index_key(cfg: Config, src: Source) -> str` (Cloud-Ziel, Schlüssel im Index); `run_backup(cfg, db, client, log, on_progress=None, now: datetime | None = None) -> RunResult`; intern `_check_sources(cfg) -> str | None` (Fehlertext oder `None`; ein Test ersetzt sie).

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_engine.py`:

```python
import logging
import os
from datetime import datetime

import pytest

from protonback import engine
from protonback.config import Config, Source
from protonback.db import Database
from protonback.engine import run_backup
from protonback.proton import ProtonClient, ProtonError

LOG = logging.getLogger("test")
NOW = datetime(2026, 12, 23, 3, 0, 0)
NAS = "/my-files/backup/nas/docs"
ARCHIV = "/my-files/backup/archive"


class Env:
    def __init__(self, tmp_path, remote):
        self.src = tmp_path / "quelle"
        (self.src / "sub").mkdir(parents=True)
        (self.src / "a.txt").write_text("hallo")
        (self.src / "sub" / "b.txt").write_text("welt")
        self.cfg = Config(sources=[Source("docs", str(self.src), "docs", require_mount=False)])
        self.db = Database(tmp_path / "index.sqlite")
        self.remote = remote

    def run(self, **kwargs):
        return run_backup(self.cfg, self.db, ProtonClient(), LOG, **({"now": NOW} | kwargs))

    def change(self, name, text):
        f = self.src / name
        f.write_text(text)
        os.utime(f, ns=(0, f.stat().st_mtime_ns + 10**10))


@pytest.fixture
def env(tmp_path, remote, monkeypatch):
    monkeypatch.setattr(engine, "RETRY_SLEEP", 0.0)
    return Env(tmp_path, remote)


def test_first_run_creates_folders_and_uploads(env):
    result = env.run()
    assert (result.status, result.new) == ("ok", 2)
    assert set(env.remote.files) == {f"{NAS}/a.txt", f"{NAS}/sub/b.txt"}
    assert set(env.db.entries(NAS)) == {"a.txt", "sub/b.txt"}


def test_second_run_does_nothing(env):
    env.run()
    result = env.run()
    assert (result.new, result.changed, result.deleted, result.failed) == (0, 0, 0, 0)


def test_changed_file_becomes_new_version_without_archive(env):
    env.run()
    env.change("a.txt", "neu")
    assert env.run().changed == 1
    assert env.remote.files[f"{NAS}/a.txt"] == ["hallo", "neu"]
    assert ARCHIV not in env.remote.folders


def test_deleted_file_moves_to_archive_with_all_versions(env):
    env.run()
    env.change("sub/b.txt", "neu")
    env.run()
    (env.src / "sub" / "b.txt").unlink()
    assert env.run().deleted == 1
    assert env.remote.files[f"{ARCHIV}/2026-12-23_03-00-00/docs/sub/b.txt"] == ["welt", "neu"]
    assert f"{NAS}/sub/b.txt" not in env.remote.files
    assert "sub/b.txt" not in env.db.entries(NAS)


def test_failed_archiving_keeps_file_and_index(env):
    env.run()
    (env.src / "a.txt").unlink()
    env.remote.patch(fail={"move": 99})
    result = env.run()
    assert (result.status, result.failed, result.deleted) == ("ok_with_errors", 1, 0)
    assert f"{NAS}/a.txt" in env.remote.files
    assert "a.txt" in env.db.entries(NAS)
    env.remote.patch(fail={})
    assert env.run().deleted == 1


def test_deleted_file_already_missing_in_cloud_is_deindexed(env):
    env.run()
    (env.src / "a.txt").unlink()
    env.remote.patch(files={f"{NAS}/sub/b.txt": ["welt"]})
    assert env.run().status == "ok"
    assert "a.txt" not in env.db.entries(NAS)


def test_missing_mount_aborts_before_any_change(env):
    env.cfg.sources[0].require_mount = True
    result = env.run()
    assert result.status == "failed" and "Mount fehlt" in result.message
    assert env.remote.files == {}


def test_empty_source_with_index_aborts(env):
    env.run()
    (env.src / "a.txt").unlink()
    (env.src / "sub" / "b.txt").unlink()
    result = env.run()
    assert result.status == "failed" and "leer" in result.message
    assert len(env.remote.files) == 2


def test_unreadable_folder_aborts(env):
    env.run()
    (env.src / "sub").chmod(0)
    try:
        result = env.run()
    finally:
        (env.src / "sub").chmod(0o755)
    assert result.status == "failed" and "nicht lesbar" in result.message
    assert len(env.remote.files) == 2


def test_mount_lost_during_scan_aborts(env, monkeypatch):
    env.run()
    answers = iter([None, "Mount fehlt: /x"])
    monkeypatch.setattr(engine, "_check_sources", lambda cfg: next(answers))
    monkeypatch.setattr(engine, "scan_source", lambda root: {"a.txt": env.db.entries(NAS)["a.txt"]})
    assert env.run().status == "failed"
    assert len(env.remote.files) == 2


def test_expired_session_and_network_error_abort(env, monkeypatch):
    env.remote.patch(logged_in=False)
    assert "Anmeldung" in env.run().message

    def offline(self):
        raise ProtonError("fetch failed")

    monkeypatch.setattr(ProtonClient, "check_session", offline)
    result = env.run()
    assert result.status == "failed" and "nicht erreichbar" in result.message


def test_upload_retries_then_reports_failure_and_catches_up(env):
    env.remote.patch(fail={"upload": 1})
    assert env.run().status == "ok"
    env.change("a.txt", "neu")
    env.remote.patch(fail={"upload": 99})
    assert (env.run().failed, env.remote.files[f"{NAS}/a.txt"]) == (1, ["hallo"])
    env.remote.patch(fail={})
    assert env.run().changed == 1


@pytest.mark.parametrize("keep_days, survivors", [(90, ["2026-12-01_03-00-00", "notizen"]),
                                                  (0, ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "notizen"])])
def test_retention(env, keep_days, survivors):
    names = ["2026-01-01_03-00-00", "2026-12-01_03-00-00", "notizen"]
    env.remote.patch(folders=["/my-files", "/my-files/backup", ARCHIV, *(f"{ARCHIV}/{n}" for n in names)])
    env.cfg.archive_keep_days = keep_days
    env.run()
    assert sorted(f.rsplit("/", 1)[1] for f in env.remote.folders if f.startswith(ARCHIV + "/")) == survivors


def test_progress_reports_start_and_end(env):
    seen = []
    env.run(on_progress=seen.append)
    assert (seen[0].total, seen[0].done, seen[-1].done) == (2, 0, 2)
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_engine.py -v`
Expected: FAIL — `ImportError` für `protonback.engine`

- [ ] **Step 3: `protonback/engine.py` implementieren**

Reihenfolge in `run_backup`:

1. `_check_sources`: Ordner vorhanden, sonst „Quelle fehlt: …"; bei `require_mount` ein Mount, sonst „Mount fehlt: …". Danach `check_session`: „Proton-Anmeldung abgelaufen — bitte neu anmelden." oder bei `ProtonError` „Proton nicht erreichbar: …".
2. Alle Quellen scannen. `OSError` → „Quelle nicht lesbar: …"; Scan leer, Index aber gefüllt → „Quelle ist leer, Abbruch zur Sicherheit: …".
3. `_check_sources` ein zweites Mal. Bis hierher endet jeder Fehler mit `RunResult("failed", …)`, ohne die Cloud zu ändern.
4. Erst alle Löschungen, dann neue und geänderte Dateien. Nach jeder Datei Index und Zähler aktualisieren.
   - Löschung: Fehlt die Datei in der Cloud schon, nur warnen und aus dem Index nehmen. Sonst `ensure_folder(<archive_dir>/<quelle>/<unterordner>)`, dann `move`.
   - Upload: `ensure_folder`, dann `upload`. In den Index kommt der `FileStat` aus dem **Scan**, damit eine Änderung während des Uploads beim nächsten Lauf auffällt.
   - Beides mit `RETRIES` Versuchen und Pause `RETRY_SLEEP * versuch`; `AuthError` und `NotFoundError` nicht wiederholen. `AuthError` beendet den Lauf („Proton-Anmeldung während des Laufs abgelaufen."), jeder andere `ProtonError` zählt als `failed`.
5. Aufräumen, außer bei `archive_keep_days == 0`: Ordner unter `archive_root`, deren Name `ARCHIVE_FORMAT` entspricht und die älter als die Frist sind, mit `trash` entfernen. Andere Namen nie anfassen. Fehlendes `archive_root` ist kein Fehler, andere Fehler nur als Warnung loggen.

- [ ] **Step 4: Tests laufen lassen**

Run: `uv run pytest tests/test_engine.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/engine.py tests/test_engine.py
git commit -m "feat: Backup-Engine mit Versionen und Archiv"
```

---

### Task 9: Befehl `protonback run`

**Files:**
- Create: `protonback/runner.py`, `protonback/__main__.py`
- Test: `tests/test_main.py`

**Interfaces:**
- Consumes: `run_backup`, `RunLock`, `AlreadyRunning`, `Database`, `config.validate`.
- Produces: `runner.execute_run(cfg, db, client, *, console: bool = False, on_start: Callable[[Path], None] | None = None, on_progress: Callable[[Progress], None] | None = None) -> RunResult` (wirft `AlreadyRunning`; auch die TUI nutzt sie); `main(argv: list[str] | None = None) -> int`; `notify(body: str) -> None`.

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_main.py`:

```python
from pathlib import Path

import pytest

from protonback import __main__ as cli
from protonback import config, runner
from protonback.config import Config, Source
from protonback.db import Database, RunLock


@pytest.fixture
def notes(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "notify", seen.append)
    return seen


@pytest.fixture
def source(tmp_path, remote, notes):
    src = tmp_path / "quelle"
    src.mkdir()
    (src / "a.txt").write_text("hi")
    config.save(Config(sources=[Source("docs", str(src), "docs", require_mount=False)]))
    return src


def last_run():
    return Database(config.state_dir() / "index.sqlite").last_runs()[0]


def test_run_uploads_and_records(source, remote, notes):
    assert cli.main(["run"]) == 0
    assert "/my-files/backup/nas/docs/a.txt" in remote.files
    assert (last_run().status, last_run().new_count) == ("ok", 1)
    assert "Lauf beendet: ok" in Path(last_run().log_path).read_text()
    assert notes == []


def test_failed_run_returns_1_and_notifies(source, remote, notes):
    remote.patch(logged_in=False)
    assert cli.main(["run"]) == 1
    assert last_run().status == "failed"
    assert "Anmeldung" in notes[0]


def test_crash_is_recorded_as_failed(source, monkeypatch):
    def crash(*args, **kwargs):
        raise RuntimeError("bumm")

    monkeypatch.setattr(runner, "run_backup", crash)
    assert cli.main(["run"]) == 1
    assert (last_run().status, last_run().message) == ("failed", "Unerwarteter Fehler: bumm")


def test_parallel_run_is_rejected(source, capsys):
    with RunLock(config.state_dir() / "run.lock"):
        assert cli.main(["run"]) == 1
    assert "bereits aktiv" in capsys.readouterr().err


@pytest.mark.parametrize("text, message", [
    ("", "Keine Quellen"),
    ("kaputt = = 1", "Konfiguration ungültig"),
    ('[[sources]]\nname = "x"\n', "Konfiguration ungültig"),
])
def test_bad_config_is_explained(capsys, text, message):
    config.config_path().parent.mkdir(parents=True)
    config.config_path().write_text(text)
    assert cli.main(["run"]) == 1
    assert message in capsys.readouterr().err
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_main.py -v`
Expected: FAIL — `ImportError` für `protonback.__main__`

- [ ] **Step 3: Implementieren**

- `execute_run`: unter `RunLock(state_dir/run.lock)` zuerst `abort_stale_runs`, dann Log `logs/run-JJJJMMTT-HHMMSS.log` (UTF-8, bei `console` zusätzlich stderr), `start_run`, `on_start(log_path)`, `run_backup`, `finish_run`. Jede unerwartete Ausnahme wird mit Traceback geloggt und zu `RunResult("failed", "Unerwarteter Fehler: …")`. Letzte Logzeile: `Lauf beendet: <status> — …` mit allen Zählern.
- `main`: Ohne Befehl Hilfe zeigen und 2 zurückgeben. Sonst Config laden und prüfen; `ValueError` und `TypeError` → „Konfiguration ungültig (<pfad>): …", keine Quellen → „Keine Quellen konfiguriert: <pfad>", beides auf stderr mit Exit 1. `run` liefert 0 nur bei Status `ok`, sonst `notify` und 1; bei `AlreadyRunning` nur die Meldung und 1.
- `notify`: `notify-send --app-name=protonback protonback <body>`, Fehler ignorieren.

- [ ] **Step 4: Gesamte Suite laufen lassen**

Run: `uv run pytest -q`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/runner.py protonback/__main__.py tests/test_main.py
git commit -m "feat: Befehl protonback run mit Log, Historie und Benachrichtigung"
```

---

### Task 10: systemd-Timer und Befehl `protonback timer`

**Files:**
- Create: `protonback/scheduler.py`
- Modify: `protonback/__main__.py`
- Test: `tests/test_scheduler.py`, `tests/test_main.py`

**Interfaces:**
- Produces: `systemd_dir() -> Path`, `exec_start() -> str`, `write_units(schedule: str) -> tuple[Path, Path]`, `install(schedule: str) -> None` (`ValueError` bei ungültigem Zeitplan, `CalledProcessError` bei systemctl-Fehlern), `next_run() -> str | None`.

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_scheduler.py`:

```python
import subprocess

import pytest

from protonback import scheduler


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake_run(args, **kwargs):
        seen.append(args)
        return subprocess.CompletedProcess(args, 1 if "quatsch" in args else 0, "", "")

    monkeypatch.setattr(scheduler.subprocess, "run", fake_run)
    return seen


def test_write_units(monkeypatch):
    monkeypatch.setattr(scheduler.shutil, "which", lambda _: "/opt/mit leer/protonback")
    service, timer = scheduler.write_units("*-*-* 03:00:00")
    assert 'ExecStart="/opt/mit leer/protonback" run' in service.read_text()
    assert "Restart=on-failure" in service.read_text()
    assert "OnCalendar=*-*-* 03:00:00" in timer.read_text()
    assert "Persistent=true" in timer.read_text()


def test_exec_start_falls_back_to_module(monkeypatch):
    monkeypatch.setattr(scheduler.shutil, "which", lambda _: None)
    assert scheduler.exec_start().endswith('" -m protonback run')


def test_install_restarts_timer_so_new_schedule_applies(calls):
    scheduler.install("*-*-* 04:00:00")
    assert calls[1:] == [["systemctl", "--user", "daemon-reload"],
                         ["systemctl", "--user", "enable", "protonback.timer"],
                         ["systemctl", "--user", "restart", "protonback.timer"]]


def test_install_rejects_invalid_schedule_before_writing(calls):
    with pytest.raises(ValueError, match="Ungültiger Zeitplan"):
        scheduler.install("quatsch")
    assert not scheduler.systemd_dir().exists()
```

In `tests/test_main.py` ergänzen:

```python
def test_timer_installs_schedule_from_config(source, monkeypatch, capsys):
    installed = []
    monkeypatch.setattr(cli.scheduler, "install", installed.append)
    monkeypatch.setattr(cli.scheduler, "next_run", lambda: "morgen")
    assert cli.main(["timer"]) == 0
    assert installed == ["*-*-* 03:00:00"]
    assert "morgen" in capsys.readouterr().out
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_scheduler.py tests/test_main.py -v`
Expected: FAIL — `protonback.scheduler` fehlt

- [ ] **Step 3: Implementieren**

`protonback.service`:

```ini
[Unit]
Description=protonback Backup-Lauf
StartLimitIntervalSec=2h
StartLimitBurst=4

[Service]
Type=oneshot
ExecStart={exec_start}
Restart=on-failure
RestartSec=10min
```

`protonback.timer`:

```ini
[Unit]
Description=protonback Zeitplan

[Timer]
OnCalendar={schedule}
Persistent=true

[Install]
WantedBy=timers.target
```

- `exec_start`: `"<pfad>" run` mit dem Pfad aus `shutil.which("protonback")`, sonst `"<sys.executable>" -m protonback run`. Pfade stehen in Anführungszeichen.
- `install`: erst `systemd-analyze calendar <schedule>`; bei Exit ≠ 0 `ValueError("Ungültiger Zeitplan: …")`, ohne etwas zu schreiben. Dann Units schreiben, `daemon-reload`, `enable`, `restart`.
- `next_run`: `systemctl --user show protonback.timer -p NextElapseUSecRealtime --value`, leer → `None`.
- `protonback timer`: `install(cfg.schedule)`, dann „Timer aktiv, nächster Lauf: …"; Fehler als Meldung auf stderr mit Exit 1.

- [ ] **Step 4: Tests laufen lassen, Units prüfen**

Run: `uv run pytest -q`
Expected: alle PASS

Run: `D=$(mktemp -d) && PROTONBACK_SYSTEMD_DIR=$D uv run python -c "from protonback import scheduler; scheduler.write_units('*-*-* 03:00:00')" && systemd-analyze --user verify $D/protonback.service $D/protonback.timer`
Expected: keine Ausgabe, Exit 0

- [ ] **Step 5: Commit**

```bash
git add protonback tests
git commit -m "feat: systemd-Timer über protonback timer"
```

---

### Task 11: README und Test am echten Konto

**Files:**
- Create: `README.md`
- Modify: `docs/proton-cli-findings.md`, `CLAUDE.md`

**Vor Step 2 muss der Nutzer zustimmen.** Getestet wird nur unter `/my-files/protonback-test`. Vorhandene Cloud-Ordner, vor allem `/my-files/Backup`, und der Papierkorb bleiben unberührt.

- [ ] **Step 1: README schreiben**

Inhalt: Zweck; Voraussetzungen (gemountete Shares, `proton-drive` 0.9.0 angemeldet, uv); Installation mit `uv tool install .`; Befehle `run` und `timer`; `loginctl enable-linger $USER`, falls der Timer ohne offene Sitzung laufen soll; wo Historie und Logs liegen; Wiederherstellen per `proton-drive filesystem download`; die Grenzen aus der Spec. Zwei Punkte gut sichtbar:

- Wie lange alte Versionen geänderter Dateien bleiben, bestimmt die Einstellung „Version history" im Proton-Konto (gratis höchstens 7 Tage).
- Beispiel für `~/.config/protonback/config.toml`:

```toml
[general]
remote_root = "/my-files/backup/nas"
archive_root = "/my-files/backup/archive"
archive_keep_days = 90            # 0 = Archiv nie aufräumen
schedule = "*-*-* 03:00:00"

[[sources]]
name = "fotos"
local_path = "/mnt/nas/fotos"     # muss ein Mount sein, sonst require_mount = false
remote_path = "fotos"
```

- [ ] **Step 2: Testlauf mit eigener Config vorbereiten**

`PROTONBACK_CONFIG_DIR` und `PROTONBACK_STATE_DIR` auf neue, leere Ordner setzen. Quelle: 10 kleine Testdateien, darunter `Größe/ä ö.txt` und eine Datei in einem Unterordner, `require_mount = false`. `remote_root = "/my-files/protonback-test/nas"`, `archive_root = "/my-files/protonback-test/archive"`.

- [ ] **Step 3: Ablauf prüfen**

| Aktion | Erwartet |
|---|---|
| `uv run protonback run` | Exit 0, 10 neu; `proton-drive filesystem list` zeigt die Dateien |
| erneut | 0 neu, 0 geändert, 0 gelöscht |
| eine Datei ändern, `run` | 1 geändert, kein Archivordner |
| dieselbe Datei löschen, `run` | 1 gelöscht, liegt unter `archive/<Zeit>/…` |
| Archivdatei herunterladen | letzter Inhalt stimmt |
| Quelle leeren, `run` | Exit 1, „Quelle ist leer", Cloud unverändert |

- [ ] **Step 4: Messen und festhalten**

Dauer pro kleinem Upload aus den Log-Zeitstempeln bestimmen und auf die Dateizahl des NAS hochrechnen. Dauert der Erstlauf dadurch länger als eine Woche, vor dem Echtbetrieb mit dem Nutzer klären, ob Dateien gesammelt hochgeladen werden sollen. Die offenen Punkte in `docs/proton-cli-findings.md` beantworten.

- [ ] **Step 5: Mit dem Nutzer in Betrieb nehmen**

Echte Quellen und Cloud-Pfade festlegen, ersten Lauf von Hand starten. Erst wenn er durch ist, `protonback timer` und `systemctl --user list-timers protonback.timer`. Testordner `/my-files/protonback-test` nur auf ausdrücklichen Wunsch in den Papierkorb verschieben.

- [ ] **Step 6: Commit**

```bash
git add README.md docs CLAUDE.md
git commit -m "docs: README und Ergebnisse des Tests am echten Konto"
```

**Haltepunkt:** Der Nutzer entscheidet, ob Etappe 2 noch gebaut wird.

---

# Etappe 2: Oberfläche

Gilt für alle Tasks: Textual 8 liest Widget-Texte über `.content`, nicht `.renderable`. Dateinamen und Fehlertexte kommen in Widgets mit `markup=False`, sonst verschwinden Namen wie `[a].txt`. Alles, was die CLI oder systemd aufruft, läuft in `@work(thread=True)`; Widgets ändert man von dort nur über `app.call_from_thread`.

### Task 12: App-Gerüst und Übersicht

**Files:**
- Create: `protonback/tui/__init__.py` (leer), `protonback/tui/app.py`, `protonback/tui/overview.py`; als Platzhalter `protonback/tui/sources.py`, `protonback/tui/runview.py`, `protonback/tui/restore.py`
- Modify: `protonback/__main__.py`
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `runner.execute_run`, `scheduler.next_run`, `ProtonClient`.
- Produces: `ProtonbackApp(client: ProtonClient | None = None)` mit `cfg`, `client`, `db`, `action_refresh()`; Tasten `q` Beenden, `b` Backup, `l` Login, `r` Aktualisieren; Tabs `tab-overview`, `tab-sources`, `tab-run`, `tab-restore`; `OverviewPanel.refresh_all()`.
- Platzhalter (leere `Vertical`-Klassen) mit den Methoden, die die App aufruft: `SourcesPanel`; `RunPanel.follow(path: Path)`, `RunPanel.show_progress(p: Progress)`, `RunPanel.poll()`; `RestorePanel.rebuild_tree()`.

- [ ] **Step 1: Failing Tests schreiben**

`tests/test_tui.py`:

```python
import pytest
from textual.widgets import Button, DataTable, Input, Label, ProgressBar, RichLog, Static, TabPane, Tree

from protonback import __main__ as cli
from protonback import config, scheduler
from protonback.config import Config, Source
from protonback.db import Database
from protonback.diff import FileStat
from protonback.engine import Progress
from protonback.tui.app import ProtonbackApp
from protonback.tui.runview import RunPanel

NAS = "/my-files/backup/nas"
ARCHIV = "/my-files/backup/archive"


@pytest.fixture(autouse=True)
def no_systemd(monkeypatch, remote):
    monkeypatch.setattr(scheduler, "next_run", lambda: "morgen 03:00")


@pytest.fixture
def source(tmp_path):
    src = tmp_path / "quelle"
    src.mkdir()
    (src / "a.txt").write_text("hallo")
    config.save(Config(sources=[Source("docs", str(src), "docs", require_mount=False)]))
    return src


async def settle(app, pilot):
    await app.workers.wait_for_complete()
    await pilot.pause()


# --- Übersicht
async def test_tabs_and_status():
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        await settle(app, pilot)
        assert [p.id for p in app.query(TabPane)] == ["tab-overview", "tab-sources", "tab-run", "tab-restore"]
        status = str(app.query_one("#status-line", Static).content)
        assert "Angemeldet" in status and "morgen 03:00" in status and "Noch keine Quellen" in status


async def test_status_shows_missing_login(remote):
    remote.patch(logged_in=False)
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        await settle(app, pilot)
        assert "Nicht angemeldet" in str(app.query_one("#status-line", Static).content)


async def test_backup_key_runs_backup(source, remote):
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        await settle(app, pilot)
        await pilot.press("b")
        await settle(app, pilot)
        assert f"{NAS}/docs/a.txt" in remote.files
        assert app.query_one("#runs-table", DataTable).row_count == 1


def test_tui_is_default_command(monkeypatch):
    started = []
    monkeypatch.setattr(ProtonbackApp, "run", lambda self: started.append(True))
    assert cli.main([]) == 0
    assert cli.main(["tui"]) == 0
    assert started == [True, True]
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_tui.py -v`
Expected: FAIL — `ModuleNotFoundError: protonback.tui`

- [ ] **Step 3: Implementieren**

- Übersicht: `Static#status-line` und `DataTable#runs-table` (Start, Status, Neu, Geändert, Gelöscht, Fehler, Hinweis). Statuszeilen: „● Angemeldet bei Proton Drive." oder „○ Nicht angemeldet — Taste L startet den Browser-Login." oder „✘ <Fehler>"; belegter Speicher von `remote_root` in GB, falls vorhanden; „Nächster Lauf: …" oder „kein Timer eingerichtet"; fehlende Mounts; „→ Noch keine Quellen — im Tab Quellen einrichten."
- `b`: erst `config.validate`, dann `execute_run` im Worker mit `on_start=RunPanel.follow` und `on_progress=RunPanel.show_progress`. Danach Meldung und `action_refresh`; bei `AlreadyRunning` nur Warnung.
- `l`: `<binary> auth login` im Worker, danach Meldung und `action_refresh`.
- `__main__.py`: neuer Befehl `tui`, auch Standard ohne Argumente. Er startet auch ohne Quellen. Textual erst dort importieren, damit `run` schlank bleibt.

- [ ] **Step 4: Tests laufen lassen**

Run: `uv run pytest -q`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback tests/test_tui.py
git commit -m "feat: Oberfläche mit Übersicht"
```

---

### Task 13: Quellen-Tab

**Files:**
- Modify: `protonback/tui/sources.py`
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `config.save`, `scheduler.install`, `app.cfg`.
- Produces: `SourcesPanel` mit `#sources-table`, `#btn-add`, `#btn-remove`, `#schedule-input`, `#keep-input`, `#btn-save`; `AddSourceScreen(ModalScreen[Source | None])` mit `#dir-tree`, `#source-name`, `#source-remote`, `#add-ok`, `#add-cancel`.

- [ ] **Step 1: Failing Tests ergänzen**

```python
# --- Quellen
async def test_save_persists_and_installs_timer(source, monkeypatch):
    installed = []
    monkeypatch.setattr(scheduler, "install", installed.append)
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        assert app.query_one("#sources-table", DataTable).row_count == 1
        app.query_one("#schedule-input", Input).value = "*-*-* 04:30:00"
        app.query_one("#keep-input", Input).value = "14"
        app.query_one("#btn-save", Button).press()
        await settle(app, pilot)
    assert (config.load().schedule, config.load().archive_keep_days) == ("*-*-* 04:30:00", 14)
    assert installed == ["*-*-* 04:30:00"]


async def test_invalid_retention_is_not_saved(source):
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        app.query_one("#keep-input", Input).value = "-5"
        app.query_one("#btn-save", Button).press()
        await settle(app, pilot)
    assert config.load().archive_keep_days == 90
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_tui.py -k "save or retention" -v`
Expected: FAIL — `NoMatches` für `#sources-table` und `#keep-input`

- [ ] **Step 3: Implementieren**

Hinzufügen öffnet den Dialog mit `DirectoryTree("/")`; leerer Cloud-Name bedeutet Name der Quelle. Entfernen löscht nur den Eintrag aus der Config, nie Dateien. Speichern: Eingaben übernehmen, `config.save` (Fehler anzeigen, nichts speichern), dann `scheduler.install`. Scheitert nur der Timer: „Config gespeichert, Timer-Installation fehlgeschlagen: …".

- [ ] **Step 4: Tests laufen lassen**

Run: `uv run pytest tests/test_tui.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/tui/sources.py tests/test_tui.py
git commit -m "feat: Quellen-Tab mit Zeitplan und Timer"
```

---

### Task 14: Lauf-Tab

**Files:**
- Modify: `protonback/tui/runview.py`
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `Progress`, `Database.last_runs`.
- Produces: `RunPanel` mit `#run-label`, `#run-progress`, `#run-log` und den Methoden aus Task 12.

- [ ] **Step 1: Failing Tests ergänzen**

```python
# --- Lauf
async def test_progress_label_and_bar():
    app = ProtonbackApp()
    async with app.run_test():
        panel = app.query_one(RunPanel)
        panel.show_progress(Progress(5, 2, "docs/[a].txt"))
        assert str(app.query_one("#run-label", Label).content) == "Datei 3 von 5: docs/[a].txt"
        assert app.query_one("#run-progress", ProgressBar).progress == 2


async def test_follows_run_started_by_timer(tmp_path):
    log = tmp_path / "run.log"
    log.write_text("erste Zeile\nhalbe")
    app = ProtonbackApp()
    async with app.run_test(size=(120, 40)) as pilot:
        app.query_one("TabbedContent").active = "tab-run"
        await pilot.pause()
        other = Database(config.state_dir() / "index.sqlite")
        run_id = other.start_run(str(log))
        panel = app.query_one(RunPanel)
        panel.poll()
        await pilot.pause()
        assert [line.text for line in app.query_one("#run-log", RichLog).lines] == ["erste Zeile"]
        other.finish_run(run_id, "ok")
        panel.poll()
        assert "ok" in str(app.query_one("#run-label", Label).content)
```

- [ ] **Step 2: Tests laufen lassen**

Run: `uv run pytest tests/test_tui.py -k "progress or follows" -v`
Expected: FAIL — `NoMatches` für `#run-label`

- [ ] **Step 3: Implementieren**

`poll` läuft jede Sekunde: Ist der neueste Lauf `running` und sein Log ein anderes, `follow` aufrufen; so erscheinen auch Timer-Läufe. Das Log ab der letzten Position binär lesen und nur ganze Zeilen anzeigen. Ist der verfolgte Lauf fertig: „Lauf beendet: <status>".

- [ ] **Step 4: Tests laufen lassen**

Run: `uv run pytest tests/test_tui.py -v`
Expected: alle PASS

- [ ] **Step 5: Commit**

```bash
git add protonback/tui/runview.py tests/test_tui.py
git commit -m "feat: Lauf-Tab mit Fortschritt und Live-Log"
```

---

### Task 15: Wiederherstellen-Tab mit Archiv

**Files:**
- Modify: `protonback/tui/restore.py`, `README.md`
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `engine.remote_path`, `engine.index_key(cfg, src)` als Schlüssel für `Database.entries`, `ProtonClient.list/download`.
- Produces: `RestorePanel` mit `#restore-tree`, `#restore-selected`, `#restore-dest`, `#btn-restore`, `rebuild_tree()`.

- [ ] **Step 1: Failing Test ergänzen**

```python
# --- Wiederherstellen
def child(node, label):
    return next(c for c in node.children if str(c.label) == label)


async def test_restore_current_and_archived_file(source, remote, tmp_path):
    day = f"{ARCHIV}/2026-12-23_03-00-00"
    remote.patch(folders=["/my-files", "/my-files/backup", NAS, f"{NAS}/docs", ARCHIV, day],
                 files={f"{NAS}/docs/a.txt": ["hallo"], f"{day}/weg.txt": ["alt"]})
    Database(config.state_dir() / "index.sqlite").upsert_file(f"{NAS}/docs", "a.txt", FileStat(5, 1))
    dest = tmp_path / "restore"
    app = ProtonbackApp()
    async with app.run_test() as pilot:
        await settle(app, pilot)
        tree = app.query_one("#restore-tree", Tree)
        app.query_one("#restore-dest", Input).value = str(dest)
        archive = child(tree.root, "Archiv")
        for label in ("2026-12-23_03-00-00", None):
            archive.expand()
            await pilot.pause()
            await settle(app, pilot)
            archive = child(archive, label) if label else archive
        for leaf in (child(child(tree.root, "docs"), "a.txt"), child(archive, "weg.txt")):
            tree.post_message(Tree.NodeSelected(leaf))
            await pilot.pause()
            app.query_one("#btn-restore", Button).press()
            await pilot.pause()
            await settle(app, pilot)
    assert (dest / "a.txt").read_text() == "hallo"
    assert (dest / "weg.txt").read_text() == "alt"
```

- [ ] **Step 2: Test laufen lassen**

Run: `uv run pytest tests/test_tui.py -k restore -v`
Expected: FAIL — `NoMatches` für `#restore-tree`

- [ ] **Step 3: Implementieren**

Oben ein Knoten je Quelle, aufgebaut aus dem Index ohne CLI-Aufruf. Darunter „Archiv": Kinder erst beim Aufklappen mit `client.list` laden, jede Ebene einmal; fehlt `archive_root`, bleibt der Knoten leer, bei anderen Fehlern Meldung und erneuter Versuch beim nächsten Aufklappen. Knoten-Daten sind der Cloud-Pfad und ob noch geladen werden muss. Ordner lassen sich ebenfalls herunterladen. Zielordner anlegen, `~` auflösen; Fehler als „Download fehlgeschlagen: …".

- [ ] **Step 4: Gesamte Suite laufen lassen**

Run: `uv run pytest -q`
Expected: alle PASS

- [ ] **Step 5: README um die Oberfläche ergänzen und mit dem Nutzer ausprobieren**

Mit der Test-Config aus Task 11 `uv run protonback` starten, eine aktuelle und eine archivierte Datei wiederherstellen.

- [ ] **Step 6: Commit**

```bash
git add protonback/tui/restore.py tests/test_tui.py README.md
git commit -m "feat: Wiederherstellen-Tab mit Archiv"
```
