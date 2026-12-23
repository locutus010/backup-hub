# protonback

Verbindet NAS-Ordner mit Proton Drive. Läuft auf dem Linux-Desktop, liest die eingehängten Shares und
nutzt die offizielle Proton-Drive-CLI. Es gibt zwei Betriebsarten:

| | Backup (Standard) | Sync |
|---|---|---|
| Befehl | `protonback` | `protonback sync` |
| Richtung | NAS → Cloud | beide |
| Geänderte Datei | neue Version in der Cloud | wird auf der anderen Seite übernommen |
| Gelöschte Datei | wandert in der Cloud ins Archiv | wird auf der anderen Seite auch gelöscht |
| Zweck | Sicherung | an beiden Orten mit denselben Dateien arbeiten |

> **Sync ist kein Backup.** Was du auf einer Seite löschst, verschwindet auch auf der anderen und liegt
> nur noch in den Papierkörben. Für wichtige Ordner richte zusätzlich das Backup ein; beides geht für
> denselben NAS-Ordner, nur die Cloud-Ziele müssen verschieden sein.

> **Wichtig: Alte Versionen halten nicht ewig.** Wie lange Proton frühere Versionen geänderter
> Dateien aufhebt, bestimmt dein Konto: im Gratis-Tarif höchstens 7 Tage, in Bezahltarifen
> einstellbar unter „Version history" ([Proton-Hilfe](https://proton.me/support/version-history)).
> `archive_keep_days` gilt nur für gelöschte Dateien im Backup.

## Voraussetzungen

- Linux mit systemd, NAS-Shares eingehängt (SMB oder NFS)
- [Proton Drive CLI](https://proton.me/support/drive-cli) 0.9.0, angemeldet mit
  `proton-drive auth login`. Gesucht wird sie im `PATH` und unter `~/.local/bin`; ein anderer Ort
  geht über die Umgebungsvariable `PROTON_DRIVE_CLI` (der Timer sieht sie nur, wenn sie auch in der
  systemd-Benutzerumgebung gesetzt ist).
- [uv](https://docs.astral.sh/uv/)

## Installation

```bash
uv tool install .
```

## Einrichten

`~/.config/protonback/config.toml` anlegen:

```toml
[general]
remote_root = "/my-files/backup/nas"
archive_root = "/my-files/backup/archive"
archive_keep_days = 90            # 0 = Archiv nie aufräumen
schedule = "*-*-* 03:00:00"       # systemd-Format, hier täglich um 3 Uhr

[[sources]]
name = "fotos"
local_path = "/mnt/nas/fotos"     # muss ein Mount sein, sonst require_mount = false
remote_path = "fotos"

[[sync]]
name = "dokumente"
local_path = "/mnt/nas/dokumente"
remote_path = "/my-files/Dokumente"   # beim Sync der volle Cloud-Pfad
```

`[[sources]]` gehört zum Backup, `[[sync]]` zum Sync. Du kannst beliebig viele davon anlegen oder eins
ganz weglassen. Der Sync läuft stündlich; anders geht es mit `sync_schedule = "*:0/30"` unter
`[general]` (hier alle 30 Minuten).

Ist nicht der Ordner selbst eingehängt, sondern ein Ordner darüber, trägst du den Mount als
`local_path` ein oder setzt `require_mount = false`. Dann schützt nur noch die Prüfung auf eine
leere oder fehlende Quelle.

Änderst du später `remote_root` oder `remote_path`, sichert der nächste Lauf alles vollständig an den
neuen Ort. Der alte Stand bleibt unverändert in der Cloud liegen.

## Benutzen

```bash
protonback                   # Backup, dasselbe wie „protonback backup"
protonback sync --dry-run    # zeigen, was der Sync tun würde
protonback sync              # abgleichen
protonback timer             # Zeitpläne einrichten, nach jeder Änderung daran erneut
```

- Der erste Lauf kann Tage dauern. Du kannst ihn jederzeit abbrechen, der nächste macht weiter.
- Verpasste Läufe holt der Timer nach. Schlägt ein Backup fehl, folgt nach 10 Minuten ein neuer
  Versuch, höchstens vier Starts in zwei Stunden.
- Soll der Timer auch ohne offene Sitzung laufen: `loginctl enable-linger $USER`. Der Zugriff auf
  die Proton-Anmeldung braucht dann einen entsperrten Schlüsselbund.
- Timer abschalten: `systemctl --user disable --now protonback.timer` oder `protonback-sync.timer`

Logs liegen 30 Tage unter `~/.local/state/protonback/logs/`, der Index in `index.sqlite` daneben. Geht der
Index verloren, lädt der nächste Lauf alles erneut an die CLI; gleicher Inhalt wird übersprungen.
Dateien, die in der Zwischenzeit gelöscht wurden, bleiben dann in der Cloud stehen. Der Sync beginnt
ohne Index wie beim ersten Mal: Er führt beide Seiten zusammen und löscht nichts.

## So arbeitet der Sync

- **Erster Lauf:** Beide Seiten werden zusammengeführt, gelöscht wird nichts.
- **Beide Seiten geändert:** Die neuere Datei behält ihren Namen, die ältere liegt als
  `Brief (Konflikt 2026-12-23).txt` daneben, auf beiden Seiten. Du bekommst eine Benachrichtigung.
- **Hier gelöscht, dort geändert:** Die geänderte Datei bleibt.
- **Papierkörbe:** Auf dem NAS liegt Gelöschtes 30 Tage unter `<sync-ordner>/.protonback/papierkorb/`, in der
  Cloud im Proton-Papierkorb, bis du ihn leerst.
- **Notbremse:** Bei mehr als 50 Löschungen, oder mehr als 20 % des Ordners ab 11 Löschungen, ändert der Lauf
  nichts und meldet sich. Stimmt die Liste im Log, bestätigst du mit `protonback sync --force`.
- **Eine Seite ganz leer:** Der Lauf bricht immer ab, auch mit `--force`. Willst du einen Ordner wirklich
  leeren, tu es auf beiden Seiten.
- **Dauer:** Der Sync muss jedes Mal alle Cloud-Ordner durchgehen, etwa 11 Minuten bei 1.000 Ordnern.
- **Ausgelassen und im Log genannt** werden Symlinks, Proton Docs und Sheets, nicht lesbare Namen und Namen, die
  auf einer Seite Datei und auf der anderen Ordner sind. An ihnen ändert der Sync nichts.

## Wiederherstellen

```bash
proton-drive filesystem list /my-files/backup/archive
```

```bash
proton-drive filesystem download -f rename -d merge "/my-files/backup/nas/fotos/bild.jpg" ~/restore
```

Der Zielordner muss vorher existieren.

## Grenzen des Backups

- Nur eine Richtung: Änderungen in der Cloud kommen nicht zurück aufs NAS. Dafür gibt es den Sync.
- Leere Ordner werden nicht gesichert und bleiben nach dem Archivieren in der Cloud stehen. Wird ein
  Ordner durch eine gleichnamige Datei ersetzt, schlägt deren Upload fehl.
- Umbenennen zählt als „gelöscht und neu": Die Datei wird neu hochgeladen, die alte archiviert.
- Symlinks werden nicht gesichert. Übersprungen und gemeldet werden Dateinamen, die die Proton-CLI
  nicht annimmt: ohne gültiges UTF-8, mit Klammern wie `{x,y}`, mit Backslash neben `[ * ? {`.
- Ist eine früher gefüllte Quelle leer, bricht der Lauf ab. Ist das gewollt, die Quelle aus der
  Config entfernen.
- Alte Archive wandern in den Proton-Papierkorb und belegen Platz, bis du ihn leerst.

## Entwicklung

```bash
uv run pytest -q
```

Die Tests brauchen kein Proton-Konto. Design und Plan liegen unter `docs/superpowers/`.
