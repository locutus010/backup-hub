# protonback

Sichert NAS-Ordner automatisch auf Proton Drive. Läuft auf dem Linux-Desktop, liest die
eingehängten Shares und lädt sie über die offizielle Proton-Drive-CLI hoch.

- **Neue Dateien** werden hochgeladen.
- **Geänderte Dateien** bekommen in der Cloud eine neue Version.
- **Gelöschte Dateien** wandern in einen Archivordner pro Lauf:
  `<archive_root>/JJJJ-MM-TT_HH-MM-SS/<quelle>/<pfad>`.

> **Wichtig: Alte Versionen halten nicht ewig.** Wie lange Proton frühere Versionen geänderter
> Dateien aufhebt, bestimmt dein Konto: im Gratis-Tarif höchstens 7 Tage, in Bezahltarifen
> einstellbar unter „Version history" ([Proton-Hilfe](https://proton.me/support/version-history)).
> `archive_keep_days` gilt nur für gelöschte Dateien.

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
```

Ist nicht der Ordner selbst eingehängt, sondern ein Ordner darüber, trägst du den Mount als
`local_path` ein oder setzt `require_mount = false`. Dann schützt nur noch die Prüfung auf eine
leere oder fehlende Quelle.

Änderst du später `remote_root` oder `remote_path`, sichert der nächste Lauf alles vollständig an den
neuen Ort. Der alte Stand bleibt unverändert in der Cloud liegen.

## Benutzen

```bash
protonback          # jetzt sichern, dasselbe wie „protonback backup"
protonback timer    # Zeitplan aus der Config einrichten, nach jeder Änderung daran erneut
```

- Der erste Lauf kann Tage dauern. Du kannst ihn jederzeit abbrechen, der nächste macht weiter.
- Verpasste Läufe holt der Timer nach. Schlägt ein Lauf fehl, folgt nach 10 Minuten ein neuer
  Versuch, höchstens vier Starts in zwei Stunden.
- Soll der Timer auch ohne offene Sitzung laufen: `loginctl enable-linger $USER`. Der Zugriff auf
  die Proton-Anmeldung braucht dann einen entsperrten Schlüsselbund.
- Timer abschalten: `systemctl --user disable --now protonback.timer`

Logs liegen unter `~/.local/state/protonback/logs/`, der Index in `index.sqlite` daneben. Geht der
Index verloren, lädt der nächste Lauf alles erneut an die CLI; gleicher Inhalt wird übersprungen.
Dateien, die in der Zwischenzeit gelöscht wurden, bleiben dann in der Cloud stehen.

## Wiederherstellen

```bash
proton-drive filesystem list /my-files/backup/archive
```

```bash
proton-drive filesystem download -f rename -d merge "/my-files/backup/nas/fotos/bild.jpg" ~/restore
```

Der Zielordner muss vorher existieren.

## Grenzen

- Nur eine Richtung: Änderungen in der Cloud kommen nicht zurück aufs NAS.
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
