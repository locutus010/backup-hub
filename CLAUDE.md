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
uv run protonback                    # Backup, auch „backup" oder „run"
uv run protonback sync --dry-run     # Sync, Probelauf
uv run protonback timer              # systemd-Timer einrichten
```

`pyproject.toml` setzt `asyncio_mode = "auto"` (für Textuals Test-Pilot) und `testpaths = ["tests"]`.

## Stand der Implementierung

Der Plan `docs/superpowers/plans/2026-07-12-protonback.md` ist die maßgebliche Quelle (am
2026-12-23 für CLI 0.9.0 überarbeitet). **Tasks 1–10 sind implementiert**, dazu
das README aus Task 11. Der Test am
echten Konto ist bestanden, ebenso der des Syncs (Plan `2026-12-23-sync.md`). Offen ist die Inbetriebnahme mit den echten Quellen. Etappe 1 (Tasks 6–11) liefert das automatische Backup ohne
Oberfläche und endet mit einem Test am echten Konto. Danach entscheidet der Nutzer, ob Etappe 2
(TUI, Tasks 12–15) gebaut wird.

Abarbeitung Task für Task mit `superpowers:subagent-driven-development` bzw.
`superpowers:executing-plans`; jeder Task endet mit einem eigenen Commit. Der Plan gibt pro Task
zuerst die Tests vor (müssen fehlschlagen), dann Schnittstellen und Regeln; den Code dazu schreibt
man selbst.

## Architektur

Ein Python-Paket, mehrere Befehle über denselben Code:

- `protonback` / `backup` / `run` — headless Backup, vom Timer `protonback` aufgerufen
- `protonback sync` — Abgleich in beide Richtungen, vom Timer `protonback-sync` aufgerufen
- `protonback timer` — richtet den Timer aus der Config ein
- `protonback tui` (noch nicht gebaut) — Textual-Cockpit; manuelle Läufe nutzen denselben `runner` im Worker-Thread

Schichtung (untere Module kennen die oberen nicht):

```
tui/ · __main__.py · scheduler.py     ← Einstieg, systemd-Units
        runner.py                     ← Lock, Log, Historie eines Laufs
        engine.py · syncer.py         ← ein Backup-Lauf · ein Sync-Lauf
        reconcile.py · trees.py       ← Sync: Entscheidung je Datei · Auflisten beider Seiten
config.py   db.py   diff.py   proton.py
```

Gemeinsamer Zustand außerhalb des Codes:

| Ablage | Pfad | Zweck |
|---|---|---|
| Config | `~/.config/protonback/config.toml` | Quellen (lokaler Mount → Proton-Pfad), Zeitplan, Aufbewahrung |
| Index | `~/.local/state/protonback/index.sqlite` | Tabelle `files` (Größe + mtime pro Datei) für schnelle Diffs, Tabelle `runs` für Historie |
| Logs | `~/.local/state/protonback/logs/run-<ts>.log` | ein Log pro Lauf, TUI liest live mit |

Backup-Strategie ist **Mirror + Versionen + Archiv**: Geändertes wird remote eine neue Version,
Gelöschtes wandert nach `<archive_root>/JJJJ-MM-TT_HH-MM-SS/<quelle>/<relpfad>`. Wie lange alte
Versionen bleiben, bestimmt das Proton-Konto (gratis höchstens 7 Tage). Uploads laufen in
Gruppen (gleicher Ordner, höchstens 50 Dateien oder 256 MB); der Index wird **nach jeder Gruppe**
aktualisiert, und nur mit Dateien, die der JSON-Bericht der CLI als erledigt ausweist — abgebrochene Läufe (Erstupload kann Tage dauern)
setzen dadurch beim nächsten Mal einfach fort.

Der **Sync** (`docs/superpowers/specs/2026-12-23-sync-design.md`) plant erst alle Sync-Ordner vollständig
(`_plan`, ändert nichts) und führt dann aus. Der gemerkte Stand je Datei liegt in `sync_files`. Er wird
nur nach nachweislich gelungener Aktion geschrieben, denn aus ihm folgen später Löschungen.

## Invarianten, die nicht gebrochen werden dürfen

- **Preflight vor jeder Remote-Änderung.** Fehlt ein Mount (`os.path.ismount`) oder ist die
  Proton-Session abgelaufen, bricht der Lauf ab, *bevor* irgendetwas archiviert oder gelöscht wird.
  Ein leerer Mount darf nie als „alles gelöscht" durchgehen, ein nicht lesbarer Ordner auch nicht.
- **Kein Löschen ohne Archiv (Backup).** Schlägt das Verschieben ins Archiv fehl, bleiben Datei und
  Indexeintrag stehen. `filesystem delete` und `empty-trash` ruft das Tool nie auf.
- **Sync: Unklar ist nicht gelöscht.** Eine unvollständige Auflistung, ein leerer oder ausgehängter Ordner
  bricht den Lauf ab. Gelöscht wird nur über Papierkörbe und nur, was auf der anderen Seite unverändert ist.
  Änderungen an `reconcile.py`, `syncer.py` oder `trees.py` immer auch gegen `tests/test_sync_random.py` prüfen.
- **Tests brauchen nie ein echtes Proton-Konto.** Die CLI wird durch das ausführbare Fake-Skript
  `tests/fakes/proton-drive` ersetzt (Remote-Zustand als JSON in `$FAKE_REMOTE`).
- **Alle Pfade sind per Env übersteuerbar**, damit Tests isoliert bleiben:
  `PROTONBACK_CONFIG_DIR`, `PROTONBACK_STATE_DIR`, `PROTONBACK_SYSTEMD_DIR`, `PROTON_DRIVE_CLI`.
- **`proton.py` isoliert die CLI-Syntax.** Weicht die reale CLI ab, ändern sich nur die
  Argumentlisten dort — die Methodensignaturen aus Task 7 bleiben stabil.
- **SQLite mit `check_same_thread=False`** (TUI-Worker schreibt); die Serialisierung übernimmt der
  `RunLock` (fcntl-Datei-Lock), nicht die DB.

## Proton-Drive-CLI — verifizierte Eigenheiten

Belegt in `docs/proton-cli-findings.md` (CLI 0.9.0, oberer Abschnitt ist maßgeblich):

- Wurzel ist **`/my-files`**, nicht `/`. `/` listet nur Top-Level-Sektionen.
- Upload immer mit `-f create-new-revision -d merge`. Ohne Strategie fragt die CLI nach und
  blockiert. Das frühere `-c/--conflict-strategy` gibt es nicht mehr.
- Zielordner müssen vorher mit `filesystem create-folder ELTERN NAME` angelegt werden.
- `list -j`: Name steht in `name.value` (nur gültig, wenn `name.ok`), Größe in
  `activeRevision.claimedSize`, ein Feld `path` gibt es nicht.
- `filesystem trash` verschiebt in den Papierkorb; der zählt weiter zum Speicherplatz.
- Fehler kommen als Text auf stderr mit Exit 1: `You need to login first`, `Node not found: …`.
- `--help` funktioniert nur für vollständige Kommandos, nicht für Gruppen.

- **`move` meldet Fehler nur im JSON, mit Exit 0.** Deshalb immer `-j` und `ok` prüfen.
- **Download macht aus `" \ : ? < > | *` im Namen `_`.** `download_many` stellt den Namen wieder her.
- Lokale Pfade mit `[ * ? {` sind Suchmuster; `_literal` in `proton.py` maskiert sie.

## Konventionen

- **UI-Texte, Logmeldungen und Fehlermeldungen auf Deutsch, Code-Bezeichner auf Englisch.**
- Conventional Commits (`feat:`, `fix:`, `test:`, `chore:`, `docs:`), Betreff auf Deutsch.
  **Kein `Co-Authored-By`-Trailer**, der Nutzer hat ihn ausdrücklich abbestellt.
- Runtime-Abhängigkeiten bewusst minimal: nur `textual` und `tomli-w`; dev nur `pytest`,
  `pytest-asyncio`. Nichts ohne Rückfrage hinzufügen.
- Bewusst ausgeschlossen (YAGNI, siehe Spec): kein Betrieb auf dem Unraid selbst (Browser-Auth),
  keine Deduplizierung/Chunking, keine clientseitige Zusatzverschlüsselung, kein Multi-Account.
