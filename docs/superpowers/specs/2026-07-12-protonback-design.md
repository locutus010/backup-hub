# protonback — Design

**Datum:** 2026-07-12
**Status:** Vom Nutzer freigegeben (Brainstorming-Session)
**Überarbeitet:** 2026-12-23 — an Proton-CLI 0.9.0 angepasst: Geändertes wird eine neue
Version, nur Gelöschtes wandert ins Archiv; Oberfläche kommt nach dem Echttest.

## Ziel

Ein Terminal-Backup-Tool (TUI), das Daten von einem Unraid-NAS auf Proton Drive
sichert. Es nutzt die offizielle Proton Drive CLI als Upload-Unterbau und läuft
auf dem Linux-Desktop des Nutzers. Einrichtung, Überwachung und
Wiederherstellung erfolgen komplett im Terminal.

## Rahmenbedingungen (geklärt)

- **Laufort:** Linux-Desktop. NAS-Shares werden per SMB/NFS gemountet; das Tool
  liest von den Mounts und lädt zu Proton hoch. Grund: Der Login der Proton
  Drive CLI läuft über den Browser und speichert die Session im
  System-Schlüsselbund (libsecret) — auf headless Unraid unpraktikabel.
- **Strategie:** Mirror + Versionen + Archiv. Proton Drive spiegelt den aktuellen
  NAS-Stand. Geänderte Dateien bekommen in der Cloud eine neue Version, gelöschte
  wandern mit allen Versionen in einen Archiv-Ordner pro Lauf
  (`<archive_root>/JJJJ-MM-TT_HH-MM-SS/<quelle>/<pfad>`).
- **Aufbewahrung alter Versionen** bestimmt das Proton-Konto, nicht das Tool: im
  Gratis-Tarif höchstens 10 Versionen für 7 Tage, in Bezahltarifen einstellbar
  (7 Tage bis 10 Jahre, https://proton.me/support/version-history). Die
  Archiv-Aufbewahrung des Tools (Standard 90 Tage) gilt nur für Gelöschtes.
- **Datenmenge:** 50–500 GB. Erstupload dauert ggf. Tage → Läufe müssen
  jederzeit abbrechbar und fortsetzbar sein.
- **Zeitplan:** Automatisch per systemd-User-Timer (`Persistent=true`,
  verpasste Läufe werden nachgeholt); TUI dient als Cockpit und für manuelle
  Läufe.
- **Stack:** Python + [Textual](https://textual.textualize.io/), Paket- und
  Umgebungsverwaltung mit `uv`.

## Architektur

Ein Werkzeug, zwei Etappen:

1. **Automatisches Backup ohne Oberfläche:** `protonback run` (headless Lauf, vom
   systemd-Timer aufgerufen) und `protonback timer` (richtet den Timer aus der Config
   ein). Einstellungen stehen in `config.toml`. Endet mit einem Test am echten Konto.
2. **Oberfläche:** `protonback tui` (Textual; Standard ohne Argumente bleibt das Backup);
   nutzt für manuelle Läufe denselben Code wie `run`.

Gemeinsamer Zustand:

| Ablage | Pfad | Inhalt |
|---|---|---|
| Config | `~/.config/protonback/config.toml` | Quellordner (Mount-Pfad → Proton-Zielpfad), Zeitplan, Archiv-Aufbewahrung (Tage) |
| Index | `~/.local/state/protonback/index.sqlite` | Pro Cloud-Ziel und Datei: Pfad, Größe, mtime, Upload-Zeitpunkt. Tabelle `runs`: Start, Dauer, Statistik, Status. Parallele Läufe verhindert ein Datei-Lock (`run.lock`). |
| Logs | `~/.local/state/protonback/logs/run-<ts>.log` | Ein Log pro Lauf; TUI liest live mit |

Die Proton Drive CLI (`proton-drive` 0.9.0) wird als Subprozess angesteuert; Syntax und
JSON-Format stehen in `docs/proton-cli-findings.md`.

## Ablauf eines Backup-Laufs

1. **Preflight:** Mountpoint-Prüfung je Quelle, Session-Prüfung per billigem
   `list`-Aufruf. Bei Fehlschlag: sauberer Abbruch mit klarem Status, keinerlei
   Änderung in der Cloud.
2. **Scan & Diff:** Lokale Dateien gegen den Index (Größe + mtime) →
   Listen *neu*, *geändert*, *gelöscht*. Kein Remote-Listing im Normalfall.
   Ist ein Ordner nicht lesbar, eine vorher gefüllte Quelle leer oder der Mount
   nach dem Scan weg, bricht der Lauf ab: Nicht Lesbares ist nicht gelöscht.
3. **Archiv:** Gelöschtes wird in der Cloud in den Archiv-Ordner dieses Laufs
   verschoben. Klappt das nicht, bleibt die Datei an ihrem Platz und im Index und
   zählt als fehlgeschlagen. Nichts wird ersatzweise gelöscht.
4. **Upload:** Fehlende Cloud-Ordner anlegen, neue Dateien hochladen, geänderte als
   neue Version. Dateien desselben Ordners gehen in Gruppen hoch (höchstens 50 Dateien
   oder 256 MB), weil das bei kleinen Dateien ein Vielfaches schneller ist. Was in einer
   Gruppe scheitert, wird einzeln wiederholt. Der Index wird **nach jeder Gruppe**
   aktualisiert → abgebrochene Läufe setzen beim nächsten Mal einfach fort.
5. **Aufräumen & Abschluss:** Archiv-Ordner älter als N Tage in den Proton-Papierkorb
   (N = 0: nie); Lauf-Statistik in die DB; bei Fehlern `notify-send`.

## TUI (Etappe 2)

Vier Ansichten (Tabs, Tastatur + Maus):

- **Übersicht:** Letzte Läufe (Status, Statistik), nächster geplanter Lauf,
  Proton-Speicherverbrauch, Login-Status; Taste für manuelles Backup.
- **Quellen:** Ordner per Dateibrowser hinzufügen/entfernen, Zeitplan wählen
  (schreibt systemd-Timer), Aufbewahrung einstellen. Statt eines
  eigenen Einrichtungs-Assistenten weist die Übersicht auf fehlende CLI, fehlende
  Anmeldung, fehlende Mounts und fehlende Quellen hin.
- **Lauf:** Live-Fortschritt (Datei x/y, aktuelle Datei), Log-Tail. Eine
  Datenrate gibt es nicht, weil die CLI keinen Fortschritt liefert.
  Auch Timer-Läufe sind hier beobachtbar (Log-Tail + DB-Polling).
- **Wiederherstellen:** Remote-Baum aus dem Index durchblättern (Archiv wird
  bei Bedarf per CLI `list` nachgeladen), Auswahl → Download in Zielordner.

## Fehlerbehandlung

- **Mount fehlt oder Quelle nicht vollständig lesbar** → Abbruch vor jeder Änderung in
  der Cloud; Grund steht in Historie, Log und Benachrichtigung.
- **Session abgelaufen / Proton nicht erreichbar** → sauberer Abbruch. Der Timer-Dienst
  versucht es alle 10 Minuten erneut, höchstens vier Starts in zwei Stunden (Netz oder
  Mount sind nach dem Hochfahren oft noch nicht da).
- **Tool stürzt ab oder wird beendet** → der nächste Lauf markiert den alten als
  „aborted" und macht beim Index weiter.
- **Upload-Fehler** → 3 Wiederholungen, dann Datei als fehlgeschlagen
  markieren und weitermachen; Lauf endet als „OK mit Fehlern",
  fehlgeschlagene Dateien kommen beim nächsten Lauf erneut dran.
- **Netz, Anmeldung oder NAS fallen während des Laufs aus** → nach jeder
  fehlgeschlagenen Datei wird der Preflight wiederholt; schlägt er fehl, endet der Lauf
  sofort, statt jede weitere Datei erfolglos zu versuchen.
- **Dateiname ist kein gültiges UTF-8** → nur diese Datei wird übersprungen und zählt als
  fehlgeschlagen; der Nutzer muss sie auf dem NAS umbenennen.
- **Parallele Läufe** → Datei-Lock; der zweite Lauf meldet „bereits aktiv".

## Tests

- Diff-Logik und Archiv-Pfadberechnung als reine Funktionen, pytest.
- Proton CLI in Tests durch Fake-Skript ersetzt (kein echtes Konto nötig).
- TUI-Smoke-Tests mit Textuals Test-Pilot.

## Bekannte Grenzen

- Leere Ordner werden nicht gesichert; nach dem Archivieren bleiben leere Ordner im
  Spiegel stehen. Wird lokal ein Ordner durch eine gleichnamige Datei ersetzt,
  scheitert deren Upload deshalb und wird als Fehler gemeldet.
- Umbenennen sieht aus wie „alt gelöscht, neu angelegt": neuer Upload plus Archiv.
- Aufgeräumte Archive belegen weiter Speicher, bis der Nutzer den Papierkorb leert.
  Das Tool leert ihn nie.

## Bewusst außen vor (YAGNI)

- Kein Laufmodus auf dem Unraid selbst (Browser-Auth-Problem).
- Keine Deduplizierung/Chunking wie restic — die Proton CLI arbeitet auf
  Dateiebene.
- Keine clientseitige Zusatzverschlüsselung (Proton verschlüsselt Ende-zu-Ende).
- Kein Multi-Account-Support.
