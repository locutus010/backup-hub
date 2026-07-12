# protonback — Design

**Datum:** 2026-07-12
**Status:** Vom Nutzer freigegeben (Brainstorming-Session)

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
- **Strategie:** Mirror + Papierkorb. Proton Drive spiegelt den aktuellen
  NAS-Stand; geänderte/gelöschte Dateien wandern vor dem Überschreiben/Entfernen
  in einen datierten Archiv-Ordner (`/archive/JJJJ-MM-TT/<pfad>`).
- **Datenmenge:** 50–500 GB. Erstupload dauert ggf. Tage → Läufe müssen
  jederzeit abbrechbar und fortsetzbar sein.
- **Zeitplan:** Automatisch per systemd-User-Timer (`Persistent=true`,
  verpasste Läufe werden nachgeholt); TUI dient als Cockpit und für manuelle
  Läufe.
- **Stack:** Python + [Textual](https://textual.textualize.io/), Paket- und
  Umgebungsverwaltung mit `uv`.

## Architektur

Zwei Teile, ein Werkzeug:

- `protonback tui` — Textual-Oberfläche (Standardbefehl ohne Argumente)
- `protonback run` — headless Backup-Lauf; wird vom systemd-Timer aufgerufen,
  die TUI nutzt für manuelle Läufe denselben Code

Gemeinsamer Zustand:

| Ablage | Pfad | Inhalt |
|---|---|---|
| Config | `~/.config/protonback/config.toml` | Quellordner (Mount-Pfad → Proton-Zielpfad), Zeitplan, Archiv-Aufbewahrung (Tage) |
| Index | `~/.local/state/protonback/index.sqlite` | Pro Datei: Pfad, Größe, mtime, Upload-Zeitpunkt. Tabelle `runs`: Start, Dauer, Statistik, Status. Lock gegen parallele Läufe. |
| Logs | `~/.local/state/protonback/logs/run-<ts>.log` | Ein Log pro Lauf; TUI liest live mit |

Die Proton Drive CLI (`proton-drive`) wird als Subprozess mit `--json`
angesteuert (`filesystem upload/download/list`, Auth-Status).

## Ablauf eines Backup-Laufs

1. **Preflight:** Mountpoint-Prüfung je Quelle (nie einen leeren Mount als
   „alles gelöscht" interpretieren). Session-Prüfung per billigem
   `list`-Aufruf. Bei Fehlschlag: sauberer Abbruch mit klarem Status, keine
   Archiv-/Löschaktionen.
2. **Scan & Diff:** Lokale Dateien gegen den Index (Größe + mtime) →
   Listen *neu*, *geändert*, *gelöscht*. Kein Remote-Listing im Normalfall.
3. **Papierkorb:** Remote-Datei für Geändertes/Gelöschtes zuerst nach
   `/archive/JJJJ-MM-TT/<relpfad>` verschieben.
4. **Upload:** Neue/geänderte Dateien einzeln hochladen; Index **nach jeder
   Datei** aktualisieren → abgebrochene Läufe setzen beim nächsten Mal einfach
   fort.
5. **Aufräumen & Abschluss:** Archiv-Ordner älter als N Tage löschen;
   Lauf-Statistik in die DB; bei Fehlern `notify-send`-Benachrichtigung.

## TUI

Vier Ansichten (Tabs, Tastatur + Maus):

- **Übersicht:** Letzte Läufe (Status, Statistik), nächster geplanter Lauf,
  Proton-Speicherverbrauch, Login-Status; Taste für manuelles Backup.
- **Quellen:** Ordner per Dateibrowser hinzufügen/entfernen, Zeitplan wählen
  (schreibt systemd-Timer), Aufbewahrung einstellen. Beim ersten Start
  Einrichtungs-Assistent: prüft `proton-drive`-Binary, stößt Browser-Login an,
  prüft Mounts.
- **Lauf:** Live-Fortschritt (Datei x/y, aktuelle Datei, Datenrate), Log-Tail.
  Auch Timer-Läufe sind hier beobachtbar (Log-Tail + DB-Polling).
- **Wiederherstellen:** Remote-Baum aus dem Index durchblättern (Archiv wird
  bei Bedarf per CLI `list` nachgeladen), Auswahl → Download in Zielordner.

## Fehlerbehandlung

- **Mount fehlt** → Abbruch vor jeglicher Archiv-/Löschaktion; Grund in der
  Übersicht sichtbar.
- **Session abgelaufen** → sauberer Abbruch; TUI-Banner „Neu anmelden" mit
  Ein-Klick-Login (öffnet Browser).
- **Upload-Fehler** → 3 Wiederholungen, dann Datei als fehlgeschlagen
  markieren und weitermachen; Lauf endet als „OK mit Fehlern",
  fehlgeschlagene Dateien kommen beim nächsten Lauf erneut dran.
- **Parallele Läufe** → Lock in SQLite; TUI meldet „läuft bereits".

## Tests

- Diff-Logik und Archiv-Pfadberechnung als reine Funktionen, pytest.
- Proton CLI in Tests durch Fake-Skript ersetzt (kein echtes Konto nötig).
- TUI-Smoke-Tests mit Textuals Test-Pilot.

## Zu verifizieren (erster Implementierungsschritt)

Kann die Proton Drive CLI serverseitig verschieben/umbenennen? Wird für den
Papierkorb-Schritt angenommen. **Fallback**, falls nicht: Geänderte Dateien mit
`--conflict-strategy` überschreiben und nur Löschungen archivieren (Download
vor dem Löschen).

## Bewusst außen vor (YAGNI)

- Kein Laufmodus auf dem Unraid selbst (Browser-Auth-Problem).
- Keine Deduplizierung/Chunking wie restic — die Proton CLI arbeitet auf
  Dateiebene.
- Keine clientseitige Zusatzverschlüsselung (Proton verschlüsselt Ende-zu-Ende).
- Kein Multi-Account-Support.
