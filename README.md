# Backup Hub

Verbindet NAS-Ordner mit Proton Drive. Läuft als Docker-Container auf dem NAS, wird im Browser bedient und nutzt die
offizielle Proton-Drive-CLI. Backup Hub selbst ist ein privates Projekt, kein offizielles Programm von Proton, und wird von
Proton nicht unterstützt.

Es gibt zwei Arten von Jobs:

| | Backup | Sync |
|---|---|---|
| Richtung | NAS → Cloud | beide |
| Geänderte Datei | alte Fassung bleibt als Version erhalten | wird auf der anderen Seite übernommen |
| Gelöschte Datei | bleibt als Version erhalten | wird auf der anderen Seite auch gelöscht |
| Zweck | Sicherung | an beiden Orten mit denselben Dateien arbeiten |

> **Sync ist kein Backup.** Was du auf einer Seite löschst, verschwindet auch auf der anderen und liegt nur noch in den
> Papierkörben. Für wichtige Ordner richte zusätzlich ein Backup ein; beides geht für denselben NAS-Ordner, nur die
> Cloud-Ordner müssen verschieden sein.

## Auf dem NAS einrichten

Das fertige Image liegt unter `ghcr.io/locutus010/backup-hub`, du musst nichts selbst bauen. Es läuft auf x86-64-Prozessoren
mit AVX2, denn das verlangt die Proton-CLI. Ob dein NAS das kann, zeigt dieser Befehl im Terminal des NAS; er muss „AVX2
vorhanden" ausgeben:

```bash
grep -qw avx2 /proc/cpuinfo && echo "AVX2 vorhanden" || echo "AVX2 fehlt"
```

### 1. Config-Ordner anlegen

Er muss dem Benutzer des Containers gehören (99:100, auf Unraid `nobody:users`):

```bash
mkdir -p /mnt/user/appdata/backup-hub && chown 99:100 /mnt/user/appdata/backup-hub
```

### 2. Compose-Stack anlegen

Diesen Text brauchst du gleich. Er steht auch in [`compose.yaml`](compose.yaml), dort mit Kommentaren:

```yaml
services:
  backup-hub:
    image: ghcr.io/locutus010/backup-hub:latest
    container_name: backup-hub
    restart: unless-stopped
    stop_grace_period: 2m
    user: "99:100"
    ports: ["8765:8765"]
    environment:
      TZ: Europe/Berlin
    volumes:
      - /mnt/user/appdata/backup-hub:/config
      - /mnt/user/Fotos:/nas/Fotos:ro
      - /mnt/user/Dokumente:/nas/Dokumente
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
```

**Vor dem Start** ersetzt du `Fotos` und `Dokumente` durch deine eigenen Freigaben, eine Zeile je Freigabe:

- Links steht der Ordner auf dem NAS, rechts immer `/nas/<Name>`. Nur was hier steht, kann Backup Hub sehen.
- Trag nur Ordner ein, die es schon gibt. Fehlende legt Docker leer an, auf Unraid entsteht dabei eine neue Freigabe.
- `:ro` am Ende heißt „nur lesen" und genügt für ein Backup. Alte Versionen lassen sich dann herunterladen, aber nicht aufs
  NAS zurücklegen. Ein Sync braucht Schreibrecht, also die Zeile ohne `:ro`.

So wird daraus ein Stack:

- **Unraid** mit dem Plugin „Compose Manager": Reiter *Docker*, ganz unten *Add New Stack*, Name `backup-hub`. Beim Stack
  *Edit Stack* → *Compose File*, Text einfügen, speichern, dann *Compose Up*.
- **Portainer:** *Stacks* → *Add stack*, Name `backup-hub`, Text in den *Web editor* einfügen, *Deploy the stack*.
- **Terminal:** Text als `compose.yaml` in einen eigenen Ordner legen und dort starten:

  ```bash
  docker compose up -d
  ```

### 3. Anmelden und verbinden

1. Den Einmalcode ablesen:

   ```bash
   docker logs backup-hub
   ```

2. `http://<NAS>:8765` öffnen und mit dem Einmalcode ein Passwort festlegen.
3. Mit Proton verbinden. Die Oberfläche zeigt dafür einen Link, der sich auf jedem Gerät öffnen lässt. Dein
   Proton-Passwort gibst du nur bei Proton selbst ein.
4. Den ersten Job anlegen, am besten mit einem kleinen Ordner, und mit „Prüfen" ansehen, was er tun würde.

### Aktualisieren

Einstellungen und Index liegen in `/config` und bleiben erhalten. In Unraid *Update Stack*, in Portainer *Update the stack* mit
*Re-pull image*, im Terminal im Ordner des Stacks:

```bash
docker compose pull && docker compose up -d
```

Wer nicht automatisch die neueste Fassung will, ersetzt `latest` durch eine Version, etwa `0.1.0`. Was sich geändert hat, steht
unter [Releases](https://github.com/locutus010/backup-hub/releases).

### Wenn etwas nicht geht

| Anzeige | Abhilfe |
|---|---|
| Log: `/config ist nicht beschreibbar` | Schritt 1 wiederholen, notfalls mit `chown -R` |
| Log: `Illegal instruction` | Der Prozessor hat kein AVX2 |
| `port is already allocated` | Links den Port ändern, etwa `"8766:8765"` |
| Job: Ordner nicht eingebunden oder leer | Pfad links vom Doppelpunkt prüfen, danach den Stack neu starten |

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

Das Image selbst bauen:

```bash
docker build -t ghcr.io/locutus010/backup-hub:latest .
```

GitHub testet jeden Stand auf `main` und startet das Image dabei mit der `compose.yaml`. Veröffentlicht wird es nur mit einem
Release: Version in `pyproject.toml` und `backup_hub/__init__.py` erhöhen, pushen, Release `vX.Y.Z` anlegen.

Die Tests brauchen kein Proton-Konto. Design und Pläne liegen unter `docs/superpowers/`.

## Fremde Bestandteile

Das Image enthält die unveränderte [Proton Drive CLI](https://github.com/ProtonDriveApps/sdk) (MIT-Lizenz, © Proton AG) und die
Schrift Schibsted Grotesk (SIL Open Font License). Die Lizenztexte liegen bei.
