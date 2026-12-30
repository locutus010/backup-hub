# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repo-Struktur (wichtig)

Dieses Verzeichnis (`/home/locutus010/claude/nas-backup/`) ist ein **eigenständiges Git-Repo**
(Zweig `main`, Remote `origin` = `github.com/locutus010/backup-hub`, **öffentlich**). Es liegt zwar im Ordner des Eltern-Repos `/home/locutus010/claude/`,
gehört aber nicht dazu: Dort ist `nas-backup/` per `.git/info/exclude` ausgeblendet. Der alte Zweig
`protonback` im Eltern-Repo ist nur noch Historie, dort nicht weiterarbeiten.

Das Projekt heißt **Backup Hub** (Befehl, Container und Ordner `backup-hub`, Python-Paket `backup_hub`). Bis zum
2026-12-24 hieß es protonback; Pläne, Specs und ältere Commits nennen noch den alten Namen.

**Vor jedem Push:** Das Repo ist öffentlich. Commits tragen nur die noreply-Adresse von GitHub (in `.git/config` gesetzt),
nie eine echte Mailadresse. Zugangsdaten, Proton-Kennungen, Anmeldelinks und echte Datei- oder Freigabenamen gehören weder in
Code noch in Doku, Tests oder Commit-Texte. Der lokale Hook `.git/hooks/pre-push` prüft das; nie mit `--no-verify` umgehen.

## Befehle

```bash
uv sync                              # Umgebung aufbauen
uv run pytest -q                     # gesamte Suite
uv run pytest tests/test_diff.py -v  # eine Datei
uv run pytest -k test_run_lock       # ein einzelner Test
uv run backup-hub backup --dry-run   # Backup, Probelauf (auch „run")
uv run backup-hub sync --job NAME    # ein einzelner Sync-Job
uv run backup-hub photos --dry-run   # Fotos aus Proton Drive laden, Probelauf
uv run backup-hub login filen        # Anmeldung bei Filen, nur mit FILEN_CLI_DATA_DIR (im Container gesetzt)
BACKUP_HUB_NAS_ROOT=/mnt/nas uv run backup-hub web   # Oberfläche auf http://127.0.0.1:8765
```

## Stand der Implementierung

Backup (`plans/2026-07-12-protonback.md`), Sync (`plans/2026-12-23-sync.md`) und Weboberfläche
(`plans/2026-12-23-web.md`, Design `specs/2026-12-23-web-design.md`) sind gebaut, alles unter `docs/superpowers/`.
Backup auf eine Festplatte: Design `specs/2026-12-28-festplatte-design.md`. Fotos aus Proton Drive laden: `specs/2026-12-29-fotos-design.md`.
Mehrere NAS-Ordner je Backup: `specs/2026-12-29-mehrere-ordner-design.md`.
Filen als zweiter Anbieter und CLIs außerhalb des Images: `plans/2026-12-25-filen.md`, Design `specs/2026-12-25-filen-design.md`.
Die früher geplante Terminal-Oberfläche und der systemd-Timer sind entfallen, die Weboberfläche ersetzt beide.
Backup, Sync und Weboberfläche sind am echten Proton-Konto getestet, Backup und Sync auch am echten Filen-Konto (nur in
`/backup-hub-test`). Den Container mit Filen hat der Nutzer selbst getestet, er läuft „soweit"; der Dauerbetrieb muss sich noch zeigen.

**Image und Release:** `.github/workflows/image.yml` testet jeden Push auf `main` und startet das Image mit `compose.yaml`
(`tests/smoke-image.sh`). Nach `ghcr.io/locutus010/backup-hub` kommt es nur mit einem GitHub-Release `vX.Y.Z`, dessen Nummer zu
`pyproject.toml` und `backup_hub/__init__.py` passt. Logs dort sind öffentlich: nie einen Anmeldelink ausgeben, und die Schalter
gegen die Ausgabe des GitHub-Ereignisses nicht entfernen, denn es enthält die echte Mailadresse.

## Architektur

Ein Python-Paket, ein Befehl mit Unterbefehlen: `backup` (Standard), `sync`, `photos`, `web`, `password`, `login`.
Im Container läuft `backup-hub web`: HTTP-Server, Planer und Läufe in einem Prozess.

Schichtung (untere Module kennen die oberen nicht):

```
__main__.py · web/ (server, api, auth, static)   ← Einstieg, HTTP, Oberfläche
        service.py                    ← Warteschlangen, Planer, Zustand je Job
        runner.py · browse.py         ← Lock, Log, Historie eines Laufs · Dateien und Versionen
        engine.py · syncer.py · photos.py   ← ein Backup-Lauf · ein Sync-Lauf · ein Foto-Lauf
        reconcile.py · trees.py       ← Sync: Entscheidung je Datei · Auflisten beider Seiten
login.py · providers.py       ← Anmeldung und Verbindung · wählt den Client eines Jobs
proton.py · filen.py          ← je ein Client
disks.py                      ← Platten finden, einrichten und der Client dafür
clis.py                       ← CLIs finden, laden, prüfen, umschalten
cloud.py                      ← gemeinsame Schnittstellen `Cloud` und `Photos` (nur lesen), Fehler, Eigenschaften der Anbieter (`CLOUDS`)
config.py  schedule.py  db.py  diff.py
```

`engine`, `syncer`, `photos`, `trees`, `browse` und `service` kennen nur `cloud.py`. Unterschiede der Anbieter stehen als Eigenschaft in
`CloudInfo` (`folds_case`, `checksums`, `local`, `photos`, `deleted`), nie als Abfrage auf den Namen. In der Oberfläche nennen nur `cloud.js` und `connect.js` Anbieter.

Die Oberfläche (`web/static/`) ist HTML, CSS und JavaScript ohne Bausystem und ohne fremde Bibliotheken. Gestaltung: `specs/2026-12-25-oberflaeche-design.md`.
Farbe trägt immer Bedeutung und steht nie allein. Farben und Abstände kommen aus den Variablen in `app.css`, hell und dunkel zugleich.
Solange ein Menü oder ein Formular offen ist oder eine Zeile gezogen wird (`sort.js`), zeichnet `jobs.js` die Liste nicht neu. Die Reihenfolge der Jobs
bestimmt allein der Nutzer (`Config.order`).

Gemeinsamer Zustand außerhalb des Codes:

| Ablage | Pfad | Zweck |
|---|---|---|
| Config | `~/.config/backup-hub/config.toml` | Jobs mit Zeitplan und Aufbewahrung; daneben `auth.json` (Passwort-Hash, Sitzungen) |
| Index | `~/.local/state/backup-hub/index.sqlite` | Tabelle `files` (Größe + mtime pro Datei) für schnelle Diffs, `runs` für Historie, `versions` für alte Fassungen, `plan_state` für Termine, `photos` für geladene Fotos, `left_folders` für entfernte Ordner |
| CLIs | `<config>/cli/<cloud>/<version>/`, Symlink `aktiv` | Von Backup Hub geladen. `PROTON_DRIVE_CLI`/`FILEN_CLI` gehen vor, PATH kommt danach |
| Filen-Anmeldung | `$FILEN_CLI_DATA_DIR/.filen-cli-auth-config` | im Container `/config/filen`, Rechte 0600, ohne Passwort |
| Logs | `~/.local/state/backup-hub/logs/run-<ts>.log` | ein Log pro Lauf, die Oberfläche liest mit |

Backup-Strategie ist **Mirror + eigene Versionen**: Vor dem Überschreiben wird die alte Fassung in der Cloud nach
`<archive_root>/<cloud-ordner des jobs>/JJJJ-MM-TT_HH-MM-SS/<relpfad>` kopiert (bei Filen verschoben), Gelöschtes dorthin verschoben (auf einer Platte nach `geloeschte-versionen`, `CloudInfo.deleted`). Beides steht in
`versions`. Auf Protons eigene Revisionen ist kein Verlass: Die CLI kann sie weder auflisten noch laden. Uploads laufen in
Gruppen (gleicher Ordner, höchstens 50 Dateien oder 256 MB); der Index wird **nach jeder Gruppe**
aktualisiert, und nur mit Dateien, die der JSON-Bericht der CLI als erledigt ausweist — abgebrochene Läufe (Erstupload kann Tage dauern)
setzen dadurch beim nächsten Mal einfach fort.

Der **Sync** (`docs/superpowers/specs/2026-12-23-sync-design.md`) plant erst alle Sync-Ordner vollständig
(`_plan`, ändert nichts) und führt dann aus. Der gemerkte Stand je Datei liegt in `sync_files`. Er wird
nur nach nachweislich gelungener Aktion geschrieben, denn aus ihm folgen später Löschungen.

## Invarianten, die nicht gebrochen werden dürfen

- **Preflight vor jeder Remote-Änderung.** Fehlt ein Mount (`os.path.ismount`) oder ist die
  Anmeldung bei der Cloud abgelaufen, bricht der Lauf ab, *bevor* irgendetwas archiviert oder gelöscht wird.
  Ein leerer Mount darf nie als „alles gelöscht" durchgehen, ein nicht lesbarer Ordner auch nicht.
  Nur am Anfang eines Laufs wartet `engine._connect` einen Ausfall der Cloud ab (`RECONNECT`), mitten im Lauf bricht er ab.
- **Kein Löschen und kein Überschreiben ohne Archiv (Backup).** Schlägt Kopieren oder Verschieben ins Archiv fehl, bleiben
  Datei und Indexeintrag stehen, und die neue Fassung wird nicht hochgeladen. `filesystem delete` und `empty-trash` ruft das Tool nie auf, bei Filen nie
  `rm --no-trash`, `trash delete` und `trash empty`.
- **Sync: Unklar ist nicht gelöscht.** Eine unvollständige Auflistung, ein leerer oder ausgehängter Ordner
  bricht den Lauf ab. Gelöscht wird nur über Papierkörbe und nur, was auf der anderen Seite unverändert ist.
  Änderungen an `reconcile.py`, `syncer.py` oder `trees.py` immer auch gegen `tests/test_sync_random.py` prüfen.
- **Freigegeben wird eine Liste, kein Lauf.** Löschungen über der Notbremse laufen nur, wenn sie genau der bestätigten
  Liste entsprechen (`approved`).
- **Wiederherstellen überschreibt nie** und verlässt den Job-Ordner nicht, auch nicht über Symlinks (`browse.py`).
- **Web:** Jede Adresse außer den öffentlichen in `api.ROUTES` verlangt eine Sitzung, jede Änderung einen passenden `Origin`.
  Dateinamen kommen nur als Textknoten in die Seite, kein `innerHTML`, nichts von fremden Servern (`tests/test_static.py`).
- **Kein Gemerktes ohne Beleg (Sync).** Nach einem Upload zählt nur `Cloud.uploaded_mark`, nie eine spätere Auflistung: Dort könnte
  schon die Fassung eines anderen Geräts stehen, und die eigene würde sie beim nächsten Lauf überschreiben.
- **Geladene CLIs werden erst nach Prüfsumme und Probestart aktiv.** Eine neueste Version wird nur so geladen, wie sie angezeigt wurde.
- **Zugangsdaten von Filen** gehen nur über die Umgebung des Prozesses an die CLI, nie in Argumente, Logs oder Meldungen. Rohausgabe der
  CLI wird nie weitergegeben, sie enthält die Mailadresse.
- **Abmelden heißt gelöscht.** Beide CLIs lassen beim Abmelden Anmeldedaten liegen (Proton ohne Netz, Filen immer), deshalb löscht Backup Hub
  selbst und meldet nur dann Erfolg. Tests dürfen dabei nie an die echte Anmeldung dieses Rechners geraten (`tests/conftest.py`).
- **Platten: nur mit Kennung, nur auf demselben Gerät.** Ein leerer Einhängepunkt ist ein beschreibbarer Ordner im Arbeitsspeicher des NAS. Deshalb
  prüft `DiskClient` bei jedem Schritt Kennung oder Gerätenummer (`_base`, `_still_there`). Geschrieben wird erst nach `.unfertig`, dann `fsync`, dann
  umbenannt, nie überschrieben. Alle Backup-Läufe gleichen vorher mit `inventory` ab, was wirklich auf der Platte ist.
- **Fotos: nur in eine Richtung.** `ProtonPhotos` darf nur die Befehle in `proton.READING` aufrufen. Auf dem NAS kommt nur etwas dazu, nichts wird
  überschrieben oder gelöscht (`photos.py`, auch gegen `tests/test_photos_random.py` prüfen).
- **Mehrere Ordner je Backup:** Pfade beginnen mit `Folder.name`, der sich nie ändert; auf das NAS übersetzt nur `Source.on_nas`. Ein entfernter
  Ordner ist nicht gelöscht: Der Index vergisst ihn, im Backup bleibt alles (`service._change_folders`, `tests/test_folders_random.py`).
- **Umgezogene Fassungen zuerst eintragen** (`engine._keep_old`): Ein Fehler kann den Lauf beenden, sie wären sonst nirgends verzeichnet.
- **Tests brauchen nie ein echtes Konto und kein Internet.** Die CLIs werden durch die ausführbaren Fake-Skripte
  `tests/fakes/proton-drive` und `tests/fakes/filen` ersetzt (Remote-Zustand als JSON in `$FAKE_REMOTE` und `$FAKE_FILEN`).
- **Alle Pfade sind per Env übersteuerbar**, damit Tests isoliert bleiben:
  `BACKUP_HUB_CONFIG_DIR`, `BACKUP_HUB_STATE_DIR`, `BACKUP_HUB_NAS_ROOT`, `BACKUP_HUB_DISK_ROOT`, `PROTON_DRIVE_CLI`, `FILEN_CLI`,
  `FILEN_CLI_DATA_DIR`.
- **`proton.py` und `filen.py` isolieren die CLIs.** Weicht eine reale CLI ab, ändert sich nur die Datei dort, `Cloud` bleibt stabil.
- **SQLite im WAL-Modus**, jede Anfrage öffnet ihre eigene Verbindung. Läufe serialisiert der `RunLock` (fcntl-Datei-Lock).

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
- **Ohne Vorschaubild kein Upload:** TIFF und unlesbare Bilder lehnt die CLI ab, `upload_many` lädt sie mit `-t` nach.
- **Download macht aus `" \ : ? < > | *` im Namen `_`.** `download_many` stellt den Namen wieder her.
- **Gleichnamige Fotos nie in einem `photo download`:** Die CLI überschreibt eins mit dem anderen und meldet trotzdem Erfolg.
- Lokale Pfade mit `[ * ? {` sind Suchmuster; `literal_path` in `proton.py` maskiert sie.

## Filen-CLI — verifizierte Eigenheiten

Belegt in `docs/filen-cli-findings.md` (CLI 0.0.36). Benutzt wird ihr WebDAV-Server auf `127.0.0.1`, je Client ein eigener Prozess:

- Immer mit `--skip-update`. Ohne Anmeldung wartet die CLI endlos, deshalb erst die Anmeldedatei prüfen.
- `getetag` ist die Kennung der Fassung: neu bei jedem Upload, gleich nach `MOVE`. Prüfsummen gibt es nicht.
- `PROPFIND` mit `Depth: 1` ist aktuell, mit `Depth: 0` kommt die Antwort aus dem Speicher des Servers.
- `PUT` ohne Inhalt meldet Erfolg, lädt aber nichts hoch; leere Dateien gehen über `filen upload`.
- `COPY` lädt alles herunter und wieder hoch, deshalb `MOVE`. Ein belegtes Ziel antwortet 403.
- Namen gelten ohne Groß- und Kleinschreibung, die Pfadsuche des Servers unterscheidet trotzdem.
- Die Anmeldedatei der CLI enthält das Passwort im Klartext; `login.py` entfernt es.

## Konventionen

- **UI-Texte, Logmeldungen und Fehlermeldungen auf Deutsch, Code-Bezeichner auf Englisch.**
- Conventional Commits (`feat:`, `fix:`, `test:`, `chore:`, `docs:`), Betreff auf Deutsch.
  **Kein `Co-Authored-By`-Trailer**, der Nutzer hat ihn ausdrücklich abbestellt.
- Runtime-Abhängigkeiten bewusst minimal: nur `tomli-w`; dev nur `pytest`.
  Nichts ohne Rückfrage hinzufügen.
- Bewusst ausgeschlossen (YAGNI, siehe Spec): mehrere Benutzer oder mehrere Konten je Anbieter, eigenes HTTPS,
  Deduplizierung/Chunking, clientseitige Zusatzverschlüsselung.
