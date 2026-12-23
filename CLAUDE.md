# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repo-Struktur (wichtig)

Dieses Verzeichnis (`/home/locutus010/claude/nas-backup/`) ist ein **eigenständiges Git-Repo**
(Zweig `main`, noch ohne Remote). Es liegt zwar im Ordner des Eltern-Repos `/home/locutus010/claude/`,
gehört aber nicht dazu: Dort ist `nas-backup/` per `.git/info/exclude` ausgeblendet. Der alte Zweig
`protonback` im Eltern-Repo ist nur noch Historie, dort nicht weiterarbeiten.

## Befehle

```bash
uv sync                              # Umgebung aufbauen
uv run pytest -q                     # gesamte Suite
uv run pytest tests/test_diff.py -v  # eine Datei
uv run pytest -k test_run_lock       # ein einzelner Test
uv run protonback run                # headless Backup-Lauf (ab Task 8)
uv run protonback                    # TUI (ab Task 10)
```

`pyproject.toml` setzt `asyncio_mode = "auto"` (für Textuals Test-Pilot) und `testpaths = ["tests"]`.

## Stand der Implementierung

Der Plan `docs/superpowers/plans/2026-07-12-protonback.md` ist die maßgebliche Quelle: er enthält
14 Tasks mit vollständigem Zielcode und Tests. **Tasks 1–5 sind implementiert** (`config.py`,
`db.py`, `diff.py`); ab **Task 6** (`proton.py` + Fake-CLI) ist noch nichts geschrieben — ebenso
fehlen `engine.py`, `__main__.py`, `scheduler.py`, `tui.py` und das README.

Abarbeitung Task für Task mit `superpowers:subagent-driven-development` bzw.
`superpowers:executing-plans`; jeder Task endet mit einem eigenen Commit. Der Plan gibt pro Task
zuerst die Tests vor (müssen fehlschlagen), dann die Implementierung.

## Architektur

Ein Python-Paket, zwei Einstiegspunkte über denselben Code:

- `protonback run` — headless Lauf, wird vom systemd-User-Timer aufgerufen
- `protonback tui` — Textual-Cockpit; manuelle Läufe nutzen dieselbe Engine im Worker-Thread

Schichtung (untere Module kennen die oberen nicht):

```
tui.py / __main__.py / scheduler.py   ← Einstieg, Logging, systemd-Units
        engine.py                     ← Orchestrierung eines Laufs
config.py   db.py   diff.py   proton.py
```

Gemeinsamer Zustand außerhalb des Codes:

| Ablage | Pfad | Zweck |
|---|---|---|
| Config | `~/.config/protonback/config.toml` | Quellen (lokaler Mount → Proton-Pfad), Zeitplan, Aufbewahrung |
| Index | `~/.local/state/protonback/index.sqlite` | Tabelle `files` (Größe + mtime pro Datei) für schnelle Diffs, Tabelle `runs` für Historie |
| Logs | `~/.local/state/protonback/logs/run-<ts>.log` | ein Log pro Lauf, TUI liest live mit |

Backup-Strategie ist **Mirror + datiertes Archiv**: Geändertes/Gelöschtes wird remote zuerst nach
`<archive_root>/JJJJ-MM-TT/<relpfad>` verschoben, erst dann überschrieben/entfernt. Der Index wird
**nach jeder einzelnen Datei** aktualisiert — abgebrochene Läufe (Erstupload kann Tage dauern)
setzen dadurch beim nächsten Mal einfach fort.

## Invarianten, die nicht gebrochen werden dürfen

- **Preflight vor jeder Remote-Änderung.** Fehlt ein Mount (`os.path.ismount`) oder ist die
  Proton-Session abgelaufen, bricht der Lauf ab, *bevor* irgendetwas archiviert oder gelöscht wird.
  Ein leerer Mount darf nie als „alles gelöscht" durchgehen.
- **Tests brauchen nie ein echtes Proton-Konto.** Die CLI wird durch das ausführbare Fake-Skript
  `tests/fakes/proton-drive` ersetzt (Remote-Zustand als JSON in `$FAKE_REMOTE`).
- **Alle Pfade sind per Env übersteuerbar**, damit Tests isoliert bleiben:
  `PROTONBACK_CONFIG_DIR`, `PROTONBACK_STATE_DIR`, `PROTONBACK_SYSTEMD_DIR`.
- **`proton.py` isoliert die CLI-Syntax.** Weicht die reale CLI ab, ändern sich nur die
  Argumentlisten dort — die Methodensignaturen (`list`, `upload`, `download`, `move`, `delete`,
  `check_session`) bleiben stabil.
- **SQLite mit `check_same_thread=False`** (TUI-Worker schreibt); die Serialisierung übernimmt der
  `RunLock` (fcntl-Datei-Lock), nicht die DB.

## Proton-Drive-CLI — verifizierte Eigenheiten

Belegt in `docs/proton-cli-findings.md` (echte `--help`-Ausgaben von `proton-drive` 0.4.6):

- Wurzel ist **`/my-files`**, nicht `/`. `/` listet nur Top-Level-Sektionen.
- Kein Top-Level-`trash`: es heißt `filesystem trash <pfad>` (in den Papierkorb).
  `filesystem delete` löscht nur bereits getrashte Elemente permanent.
- `-c/--conflict-strategy` muss **immer** explizit gesetzt werden (`merge|keep-both|replace|skip`) —
  ohne Flag fragt die CLI interaktiv nach und blockiert den Wrapper.
- `filesystem move` und `filesystem rename` existieren serverseitig; der im Spec vorgesehene
  Download-Reupload-Fallback ist damit nur noch Notnagel.
- `--help` funktioniert nur für vollständige Kommandos, nicht für Gruppen (`filesystem --help`
  schlägt fehl).
- Fehlende Session: `filesystem list / --json` → `You need to login first` auf stderr, Exit 1.

Noch nicht verifizierbar ohne echten Login: JSON-Feldnamen von `filesystem list --json`, ob Upload
fehlende Zielordner anlegt, JSON-Form von Fehlern. Beim ersten echten Testlauf (Task 14) nachprüfen.

## Konventionen

- **UI-Texte, Logmeldungen und Fehlermeldungen auf Deutsch, Code-Bezeichner auf Englisch.**
- Conventional Commits (`feat:`, `fix:`, `test:`, `chore:`, `docs:`), Betreff auf Deutsch.
  **Kein `Co-Authored-By`-Trailer** — der Plan schreibt in seinen Global Constraints noch einen vor,
  der Nutzer hat ihn ausdrücklich abbestellt; die Nutzervorgabe gewinnt.
- Runtime-Abhängigkeiten bewusst minimal: nur `textual` und `tomli-w`; dev nur `pytest`,
  `pytest-asyncio`. Nichts ohne Rückfrage hinzufügen.
- Bewusst ausgeschlossen (YAGNI, siehe Spec): kein Betrieb auf dem Unraid selbst (Browser-Auth),
  keine Deduplizierung/Chunking, keine clientseitige Zusatzverschlüsselung, kein Multi-Account.
