# Backup Hub

Verbindet NAS-Ordner mit Proton Drive. Läuft als Docker-Container auf dem NAS, wird im Browser bedient und nutzt die
offizielle Proton-Drive-CLI. Es gibt zwei Arten von Jobs:

| | Backup | Sync |
|---|---|---|
| Richtung | NAS → Cloud | beide |
| Geänderte Datei | alte Fassung bleibt als Version erhalten | wird auf der anderen Seite übernommen |
| Gelöschte Datei | bleibt als Version erhalten | wird auf der anderen Seite auch gelöscht |
| Zweck | Sicherung | an beiden Orten mit denselben Dateien arbeiten |

> **Sync ist kein Backup.** Was du auf einer Seite löschst, verschwindet auch auf der anderen und liegt nur noch in den
> Papierkörben. Für wichtige Ordner richte zusätzlich ein Backup ein; beides geht für denselben NAS-Ordner, nur die
> Cloud-Ordner müssen verschieden sein.

## Auf dem NAS einrichten (Unraid, x86-64)

1. Dieses Verzeichnis aufs NAS kopieren, zum Beispiel nach `/mnt/user/appdata/backup-hub-src`.
2. Im Terminal des NAS den Config-Ordner anlegen und dem Container-Benutzer geben:

   ```bash
   mkdir -p /mnt/user/appdata/backup-hub && chown 99:100 /mnt/user/appdata/backup-hub
   ```

3. In `compose.yaml` unter `volumes` deine Freigaben eintragen, jede als `/nas/<Name>`. Für ein Backup genügt `:ro`
   (nur lesen), dann lassen sich alte Versionen aber nur herunterladen und nicht aufs NAS zurücklegen.
   Ein Sync braucht Schreibrecht.
4. Bauen und starten (auf Unraid mit dem Plugin „Compose Manager"):

   ```bash
   cd /mnt/user/appdata/backup-hub-src && docker compose up -d --build
   ```

5. Den Einmalcode ablesen:

   ```bash
   docker logs backup-hub
   ```

6. `http://<NAS>:8765` öffnen, mit dem Einmalcode ein Passwort festlegen, mit Proton verbinden, den ersten Job anlegen.

Zum Verbinden zeigt die Oberfläche einen Link zu Proton. Er lässt sich auf jedem Gerät öffnen.

**Ohne Compose** leistet dieser Befehl dasselbe, nachdem du das Image mit `docker build -t backup-hub .` gebaut hast:

```bash
docker run -d --name backup-hub --restart unless-stopped --stop-timeout 120 --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true -p 8765:8765 \
  -v /mnt/user/appdata/backup-hub:/config \
  -v /mnt/user/Fotos:/nas/Fotos:ro -v /mnt/user/Dokumente:/nas/Dokumente backup-hub
```

**Aktualisieren:** neuen Stand aufs NAS kopieren und Schritt 4 wiederholen. Einstellungen und Index liegen in `/config`.

**Passwort vergessen:**

```bash
docker exec -it backup-hub backup-hub password
```

## Sicherheit

- **Die Proton-Anmeldung liegt unverschlüsselt im Config-Ordner.** Wer ihn lesen kann, kommt an dein ganzes Drive. Gib ihn
  nicht als Netzwerkfreigabe frei und nimm ihn in kein unverschlüsseltes Backup auf.
- **Nur fürs Heimnetz.** Die Oberfläche spricht HTTP ohne Verschlüsselung. Leite den Port nicht ins Internet weiter; von
  unterwegs geht es über ein VPN oder einen Reverse-Proxy mit HTTPS.

## So arbeitet das Backup

- Der erste Lauf kann Tage dauern. Du kannst ihn anhalten oder den Container neu starten, danach geht es weiter.
- **Alte Versionen** liegen als Kopien im Ordner für alte Versionen in deinem Drive und belegen dort Platz. Je Job stellst du ein, wie
  lange sie bleiben. Danach kommen sie in den Proton-Papierkorb und zählen weiter, bis du ihn leerst.
- Versionen gibt es ab dem ersten Lauf mit Backup Hub, nicht rückwirkend.
- **Wiederherstellen** überschreibt nie. Ist der Name belegt, liegt die alte Fassung als `Brief (Stand 2026-12-19 03-00).txt`
  daneben.
- Schlägt ein geplanter Lauf fehl, folgen bis zu drei Versuche im Abstand von zehn Minuten. Verpasste Termine holt
  Backup Hub einmal nach.
- Leere Ordner und Symlinks werden nicht gesichert. Umbenennen zählt als „gelöscht und neu".
- Übersprungen und gemeldet werden Namen, die die Proton-CLI nicht annimmt: ohne gültiges UTF-8, mit Klammern wie
  `{x,y}`, mit Backslash neben `[ * ? {`.
- Ist ein früher gefüllter Ordner plötzlich leer oder nicht eingebunden, bricht der Lauf ab, ohne etwas zu ändern.
- Geht der Index in `/config/state` verloren, vergleicht der nächste Lauf alle Dateien neu; Gleiches wird nicht noch einmal
  hochgeladen. Die Liste der alten Versionen ist dann weg, die Kopien selbst liegen weiter im Drive.

## So arbeitet der Sync

- **Erster Lauf:** Beide Seiten werden zusammengeführt, gelöscht wird nichts.
- **Beide Seiten geändert:** Die neuere Datei behält ihren Namen, die ältere liegt als `Brief (Konflikt 2026-12-23).txt`
  daneben, auf beiden Seiten.
- **Hier gelöscht, dort geändert:** Die geänderte Datei bleibt.
- **Papierkörbe:** Auf dem NAS liegt Gelöschtes 30 Tage unter `<ordner>/.backup-hub/papierkorb/` und lässt sich in der
  Oberfläche zurücklegen. In der Cloud liegt es im Proton-Papierkorb, bis du ihn leerst.
- **Notbremse:** Bei mehr als 50 Löschungen, oder mehr als 20 % des Ordners ab 11 Löschungen, hält der Job an und zeigt die
  Liste. Gelöscht wird erst, wenn du genau diese Liste freigibst.
- **Eine Seite ganz leer:** Der Lauf bricht immer ab. Willst du einen Ordner wirklich leeren, tu es auf beiden Seiten.
- **Dauer:** Der Sync geht jedes Mal alle Cloud-Ordner durch, etwa 11 Minuten bei 1.000 Ordnern.
- **Ausgelassen und im Log genannt** werden Symlinks, Proton Docs und Sheets, nicht lesbare Namen und Namen, die auf einer
  Seite Datei und auf der anderen Ordner sind.

## Ohne Docker, im Terminal

Unter Linux mit [uv](https://docs.astral.sh/uv/) und der [Proton Drive CLI](https://proton.me/support/drive-cli) 0.9.0
(angemeldet mit `proton-drive auth login`):

```bash
uv tool install .
```

Die Jobs stehen in `~/.config/backup-hub/config.toml`:

```toml
[general]
remote_root = "/my-files/backup/nas"
archive_root = "/my-files/backup/archive"

[[sources]]                       # Backup
name = "Fotos"
local_path = "/mnt/nas/fotos"     # muss ein Mount sein, sonst require_mount = false
remote_path = "fotos"             # unterhalb von remote_root
schedule = "daily 03:00"          # manual, hourly, daily HH:MM, weekly 0-6 HH:MM (0 = Montag)
keep_days = 90                    # 0 = unbegrenzt

[[sync]]
name = "Dokumente"
local_path = "/mnt/nas/dokumente"
remote_path = "/my-files/Dokumente"   # beim Sync der volle Cloud-Pfad
schedule = "hourly"
```

```bash
backup-hub backup --dry-run          # zeigen, was passieren würde
backup-hub sync --job Dokumente      # einen einzelnen Job ausführen
backup-hub sync --force              # angehaltene Löschungen freigeben
BACKUP_HUB_NAS_ROOT=/mnt/nas backup-hub web   # Oberfläche und Zeitpläne auf http://127.0.0.1:8765
```

Zeitpläne laufen nur, solange `backup-hub web` läuft. Logs liegen 30 Tage unter `~/.local/state/backup-hub/logs/`.

## Entwicklung

```bash
uv run pytest -q
```

Die Tests brauchen kein Proton-Konto. Design und Pläne liegen unter `docs/superpowers/`.
