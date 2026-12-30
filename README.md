# Backup Hub

Sichert NAS-Ordner nach Proton Drive, Filen oder auf eine Festplatte am NAS, je Job wählbar. Läuft als Docker-Container auf dem NAS, wird im Browser
bedient und nutzt die offiziellen CLIs beider Anbieter. Backup Hub selbst ist ein privates Projekt, kein offizielles Programm
von Proton oder Filen, und wird von beiden nicht unterstützt.

Es gibt drei Arten von Jobs:

| | Backup | Sync | Fotos laden |
|---|---|---|---|
| Richtung | NAS → Cloud oder Festplatte | NAS ↔ Cloud | Proton Drive → NAS |
| Geänderte Datei | alte Fassung bleibt als Version erhalten | wird auf der anderen Seite übernommen | beide Fassungen bleiben |
| Gelöschte Datei | bleibt als Version erhalten | wird auf der anderen Seite auch gelöscht | bleibt auf dem NAS |
| Zweck | Sicherung | an beiden Orten mit denselben Dateien arbeiten | Handyfotos aufs NAS holen |

> **Sync ist kein Backup.** Was du auf einer Seite löschst, verschwindet auch auf der anderen und liegt nur noch in den
> Papierkörben. Für wichtige Ordner richte zusätzlich ein Backup ein; beides geht für denselben NAS-Ordner, nur die
> Cloud-Ordner müssen verschieden sein.

## Auf dem NAS einrichten

Das fertige Image liegt unter `ghcr.io/locutus010/backup-hub`, du musst nichts selbst bauen. Es läuft auf x86-64-Prozessoren
mit AVX2, denn das verlangen beide CLIs. Ob dein NAS das kann, zeigt dieser Befehl im Terminal des NAS; er muss „AVX2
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
  NAS zurücklegen. Ein Sync und das Laden von Fotos brauchen Schreibrecht, also die Zeile ohne `:ro`.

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
3. Unter *Einstellungen* beim gewünschten Anbieter die CLI laden. Sie kommt direkt vom Anbieter, wird geprüft und liegt
   danach unter `/config/cli`. Getestet ist Backup Hub mit Proton-CLI 0.9.0 und Filen-CLI 0.0.36.
4. Verbinden:
   - **Proton Drive:** Die Oberfläche zeigt einen Link, der sich auf jedem Gerät öffnen lässt. Dein Proton-Passwort gibst du
     nur bei Proton selbst ein.
   - **Filen:** E-Mail, Passwort und je nach Konto den 2FA-Code eingeben. Ohne HTTPS geht das unverschlüsselt durch dein
     Heimnetz. Sicherer ist das Terminal des NAS:

     ```bash
     docker exec -it backup-hub backup-hub login filen
     ```

5. Den ersten Job anlegen, am besten mit einem kleinen Ordner, und im Menü „…" des Jobs mit „Nur prüfen" ansehen, was er tun würde.

**Reihenfolge der Jobs:** Zieh einen Job am Griff links in seiner Zeile an die gewünschte Stelle, mit Escape brichst du ab. Ohne Maus geht das
im Menü „…" mit „Nach oben" und „Nach unten". Neue Jobs kommen ans Ende. Sind mehrere Jobs derselben Art zur gleichen Zeit fällig, laufen sie auch in
dieser Reihenfolge.

### Aktualisieren

Einstellungen und Index liegen in `/config` und bleiben erhalten. In Unraid *Update Stack*, in Portainer *Update the stack* mit
*Re-pull image*, im Terminal im Ordner des Stacks:

```bash
docker compose pull && docker compose up -d
```

Wer nicht automatisch die neueste Fassung will, ersetzt `latest` durch eine Version, etwa `0.9.2`. Was sich geändert hat, steht
unter [Releases](https://github.com/locutus010/backup-hub/releases).

**Von 0.1.0 auf 0.2.0:** Die Proton-CLI steckt nicht mehr im Image. Öffne nach dem Update einmal Backup Hub und klick auf
„Proton-CLI 0.9.0 laden". Bis dahin laufen keine Jobs. Anmeldung, Jobs und Versionen bleiben erhalten.

**CLIs** aktualisierst du getrennt davon unter *Einstellungen*. Die vorige Version bleibt liegen, du kannst also zurückwechseln.

### Wenn etwas nicht geht

| Anzeige | Abhilfe |
|---|---|
| Log: `/config ist nicht beschreibbar` | Schritt 1 wiederholen, notfalls mit `chown -R` |
| CLI ist noch nicht geladen | *Einstellungen*, dort beim Anbieter laden |
| CLI startet nicht, „braucht AVX2" | Der Prozessor hat kein AVX2 |
| „Der Config-Ordner erlaubt keine Programme" | `/config` liegt auf einem Laufwerk mit `noexec`, nimm einen anderen Ordner |
| Filen: „Dein Konto braucht einen 2FA-Code" | Den aktuellen Code aus deiner Authenticator-App mit eingeben |
| `port is already allocated` | Links den Port ändern, etwa `"8766:8765"` |
| Job: „nicht erreichbar" | Backup Hub versucht es beim Start etwa zwei Minuten lang selbst erneut. Bleibt es dabei, Internet und Status des Anbieters prüfen. Der Grund steht unter *Läufe* im Log, bei „Nur prüfen" in `docker logs backup-hub` |
| Job: Ordner nicht eingebunden oder leer | Pfad links vom Doppelpunkt prüfen, danach den Stack neu starten |

**Passwort vergessen:**

```bash
docker exec -it backup-hub backup-hub password
```

## Sicherheit

- **Die Anmeldungen liegen unverschlüsselt im Config-Ordner.** Wer ihn lesen kann, kommt an alles in deiner Cloud. Gib ihn
  nicht als Netzwerkfreigabe frei und nimm ihn in kein unverschlüsseltes Backup auf. Dein Filen-Passwort selbst wird nicht
  gespeichert, wohl aber der Schlüssel zu deinen Dateien.
- **Abmelden:** Unter *Einstellungen* meldest du dich von Proton oder Filen ab. Backup Hub löscht dann die Anmeldedaten auf dem
  NAS, auch ohne Internet. Dateien, Jobs und alte Versionen bleiben. Beim Anbieter selbst ändert sich nichts: Könnte jemand eine
  Kopie des Config-Ordners haben, beende die Sitzung zusätzlich in deinem Proton-Konto oder ändere dein Filen-Passwort.
- **Nur fürs Heimnetz.** Die Oberfläche spricht HTTP ohne Verschlüsselung. Leite den Port nicht ins Internet weiter; von
  unterwegs geht es über ein VPN oder einen Reverse-Proxy mit HTTPS.

## So arbeitet das Backup

- Der erste Lauf kann Tage dauern. Du kannst ihn anhalten oder den Container neu starten, danach geht es weiter.
- **Alte Versionen** liegen neben den Backups in deiner Cloud und belegen dort Platz: frühere Fassungen geänderter Dateien unter
  `alte-versionen`, auf dem NAS gelöschte Dateien unter `geloeschte-versionen`, beide nach Job und Zeitpunkt des Laufs geordnet. Je
  Job stellst du ein, wie lange sie bleiben. Danach kommen sie in den Papierkorb der Cloud und zählen weiter, bis er geleert wird.
- **Bis 0.9.1** lag bei Proton Drive und Filen beides zusammen unter `archive`. Das bleibt dort, lässt sich weiter zurückholen und läuft
  wie eingestellt ab. Brauchst du es nicht mehr, kannst du den Ordner `archive` in der Cloud löschen, Backup Hub nimmt die Einträge beim
  nächsten Lauf des Jobs aus der Liste.
- Versionen gibt es ab dem ersten Lauf mit Backup Hub, nicht rückwirkend.
- **Wiederherstellen** überschreibt nie. Ist der Name belegt, liegt die alte Fassung als `Brief (Stand 2026-12-19 03-00).txt`
  daneben.
- Schlägt ein geplanter Lauf fehl, folgen bis zu drei Versuche im Abstand von zehn Minuten. Verpasste Termine holt
  Backup Hub einmal nach.
- Leere Ordner und Symlinks werden nicht gesichert. Umbenennen zählt als „gelöscht und neu".
- Übersprungen und gemeldet werden bei Proton Namen, die dessen CLI nicht annimmt: ohne gültiges UTF-8, mit Klammern wie
  `{x,y}`, mit Backslash neben `[ * ? {`.
- Ist ein früher gefüllter Ordner plötzlich leer oder nicht eingebunden, bricht der Lauf ab, ohne etwas zu ändern.
- Geht der Index in `/config/state` verloren, vergleicht der nächste Lauf alle Dateien neu; Gleiches wird nicht noch einmal
  hochgeladen. Die Liste der alten Versionen ist dann weg, die Kopien selbst liegen weiter in der Cloud.

## So arbeitet der Sync

- **Erster Lauf:** Beide Seiten werden zusammengeführt, gelöscht wird nichts.
- **Beide Seiten geändert:** Die neuere Datei behält ihren Namen, die ältere liegt als `Brief (Konflikt 2026-12-23).txt`
  daneben, auf beiden Seiten.
- **Hier gelöscht, dort geändert:** Die geänderte Datei bleibt.
- **Papierkörbe:** Auf dem NAS liegt Gelöschtes unter `<ordner>/.backup-hub/papierkorb/`, 30 Tage oder so lange, wie du es beim
  Job einstellst (0 = unbegrenzt). Älteres löscht der nächste Lauf endgültig. Bis dahin lässt es sich in der
  Oberfläche zurücklegen. In der Cloud liegt es in deren Papierkorb, bis er geleert wird.
- **Notbremse:** Bei mehr als 50 Löschungen, oder mehr als 20 % des Ordners ab 11 Löschungen, hält der Job an und zeigt die
  Liste. Gelöscht wird erst, wenn du genau diese Liste freigibst.
- **Eine Seite ganz leer:** Der Lauf bricht immer ab. Willst du einen Ordner wirklich leeren, tu es auf beiden Seiten.
- **Dauer:** Der Sync geht jedes Mal alle Cloud-Ordner durch, bei Proton etwa 11 Minuten je
  1.000 Ordner, bei Filen nach ersten Messungen unter einer Minute.
- **Ausgelassen und im Log genannt** werden Symlinks, Proton Docs und Sheets, nicht lesbare Namen und Namen, die auf einer
  Seite Datei und auf der anderen Ordner sind.

## Mehrere Ordner in einem Backup

Ein Backup-Job kann mehrere NAS-Ordner sichern: im Formular auf *Weiterer Ordner* klicken, mit dem Papierkorb-Symbol nimmst du einen wieder
heraus. Sync und Foto-Jobs haben immer genau einen Ordner.

- **Ablage:** Jeder Ordner bekommt im Backup einen eigenen Unterordner. Ergänzt du einen bestehenden Job, bleiben die bisherigen Dateien, wo
  sie sind, und nur die neuen Ordner bekommen einen Unterordner.
- **Herausgenommen** heißt nur: wird nicht mehr gesichert. Auf dem NAS passiert nichts, und was schon im Backup liegt, bleibt dort. Den Platz
  gibst du selbst frei, indem du es dort löschst. Nimmst du den Ordner wieder auf, macht der Job an der alten Stelle weiter.
- **Fehlt ein Ordner oder ist er plötzlich leer,** hält der ganze Job an und ändert nichts.
- **Anderer Pfad:** Trägst du bei einem Ordner mit eigenem Unterordner einen anderen Pfad ein, zählt das als neuer Ordner.

## Fotos aus Proton Drive laden

Die Proton-App am Handy sichert deine Fotos in Proton Drive. Ein Foto-Job holt sie von dort aufs NAS, **immer nur in diese Richtung**: In
Proton Drive wird nichts hochgeladen, geändert oder gelöscht.

**Einrichten:** Job anlegen, als Ziel *Proton Drive* und als Art *Fotos aus Proton Drive laden* wählen, dann einen eigenen Ordner auf dem
NAS. Er braucht Schreibrecht, seine Zeile im Stack steht also ohne `:ro`. Bei vielen Fotos dauert der erste Lauf Stunden. Du kannst ihn
jederzeit anhalten, der nächste macht dort weiter.

- **Ablage:** nach Aufnahmedatum in Ordnern wie `2026/2026-12`, im Original. Das Video eines Live-Photos liegt neben dem Bild.
- **Auf dem NAS kommt nur etwas dazu.** Löschst du ein Foto am Handy oder in Proton Drive, bleibt es auf dem NAS. Ist ein Name schon belegt,
  heißt das neue Foto `IMG_1 (2).HEIC`.
- **Aufräumen auf dem NAS hält nicht:** Was du dort löschst, verschiebst oder bearbeitest, lädt der nächste Lauf wieder an seinen Platz.
- **Geprüft** wird jede Datei mit der Prüfsumme von Proton. Erst dann gilt sie als gesichert.
- **Nicht dabei:** Alben, mit dir geteilte Fotos und alles, was die Proton-App noch nicht hochgeladen hat.
- **Noch sicherer:** Leg für denselben Ordner zusätzlich ein Backup auf eine Festplatte an. Ein Sync mit diesem Ordner geht nicht, er würde
  die Fotos wieder hochladen.

## Offline-Backup auf eine Festplatte

Eine Platte, die nur zum Sichern am NAS hängt, schützt auch vor Schadsoftware und vor einem gesperrten Cloud-Konto. Backup Hub legt die
Dateien dort als normale Ordner ab, lesbar an jedem Rechner.

**Einrichten (Unraid mit dem Plugin Unassigned Devices):**

1. Im Stack diese Zeile unter `volumes` ergänzen und ihn aktualisieren. Nimm immer den ganzen Ordner `/mnt/disks`, nicht die einzelne
   Platte, und lass `rslave` stehen: Sonst sieht der Container später angeschlossene Platten nicht, oder Unraid kann sie nicht sauber
   aushängen.

   ```yaml
      - /mnt/disks:/offline:rslave
   ```

2. Platte einhängen. Darf Backup Hub nicht darauf schreiben, hilft im Terminal des NAS `chown 99:100 /mnt/disks/NAME`.
3. Einen Job anlegen, als Ziel „Festplatte am NAS" und dann die Platte wählen. Sie bekommt eine kleine Kennungsdatei
   (`.backup-hub-platte.json`), an der Backup Hub sie künftig erkennt. Bitte nicht löschen.
4. Den ersten Lauf von Hand starten.

**So arbeitet es:**

- **Start:** „Bei jedem Anschließen", nach Zeitplan oder von Hand. Fehlt die Platte zum Termin, wartet der Job und startet, sobald sie da
  ist. Bemerkt wird sie innerhalb weniger Sekunden.
- **Aushängen** machst du in Unraid. Links in der Leiste steht, ob die Platte gerade benutzt wird.
- **Auf der Platte** liegt der aktuelle Stand unter `backup-hub/aktuell`, frühere Fassungen geänderter Dateien unter
  `backup-hub/alte-versionen` und auf dem NAS gelöschte Dateien unter `backup-hub/geloeschte-versionen`, beide nach Job und Zeitpunkt
  des Laufs geordnet. Abgelaufenes wird endgültig gelöscht, einen Papierkorb gibt es dort nicht. Was Backup Hub bis 0.9.0 als gelöscht
  abgelegt hat, bleibt in `alte-versionen`, bis es abläuft.
- **Jeder Lauf sieht nach, was wirklich auf der Platte ist.** Fehlt dort etwas oder hat es die falsche Größe, kopiert er es neu.
- **Ein Job gehört zu einer Platte.** Für eine zweite legst du einen zweiten Job an.
- **Nicht verschlüsselt:** Wer die Platte hat, kann alles lesen. Dagegen hilft nur eine verschlüsselt formatierte Platte.
- **Dateisystem:** Am besten XFS, ext4 oder Btrfs. exFAT und NTFS unterscheiden Groß- und Kleinschreibung meist nicht, FAT32 kann keine Dateien ab 4 GB.

## Was bei Filen anders ist

- **Groß- und Kleinschreibung:** Für Filen sind `Foto.jpg` und `foto.jpg` im selben Ordner dieselbe Datei. Liegen auf dem NAS
  beide, sichert das Backup eine davon und meldet die andere als Fehler. Der Sync lässt beide aus und nennt sie im Log.
- **Alte Versionen:** Die bisherige Datei zieht nach `alte-versionen` um, dann kommt die neue. Scheitert der Upload dazwischen, liegt
  sie bis zum nächsten Lauf nur dort.
- **Prüfung:** Filen nennt keine Prüfsummen. Ob eine Datei schon in der Cloud ist, erkennt das Backup an Größe und
  Änderungsdatum, der Sync lädt sie im Zweifel zum Vergleich herunter.
- **Cloud wechseln:** Ein Job bleibt bei seinem Anbieter. Für den anderen legst du einen neuen Job an.

## Ohne Docker, im Terminal

Unter Linux mit [uv](https://docs.astral.sh/uv/) und der CLI deines Anbieters: der
[Proton Drive CLI](https://proton.me/support/drive-cli) (angemeldet mit `proton-drive auth login`) oder der
[Filen CLI](https://github.com/FilenCloudDienste/filen-cli) (`filen` starten, anmelden und angemeldet bleiben):

```bash
uv tool install .
```

Die Jobs stehen in `~/.config/backup-hub/config.toml`:

```toml
[general]
remote_root = "/my-files/backup/nas"
archive_root = "/my-files/backup/alte-versionen"
deleted_root = "/my-files/backup/geloeschte-versionen"

[filen]                           # dasselbe für Jobs mit Filen
remote_root = "/backup/nas"
archive_root = "/backup/alte-versionen"
deleted_root = "/backup/geloeschte-versionen"

[[sources]]                       # Backup
name = "Fotos"
local_path = "/mnt/nas/fotos"     # muss ein Mount sein, sonst require_mount = false
remote_path = "fotos"             # unterhalb von remote_root
schedule = "daily 03:00"          # manual, hourly, daily HH:MM, weekly 0-6 HH:MM (0 = Montag)
keep_days = 90                    # 0 = unbegrenzt
# Weitere Ordner für diesen Job, jeder mit eigenem Unterordner im Backup:
# more = [{ path = "/mnt/nas/bilder", name = "bilder" }]
cloud = "proton"                  # oder "filen"; Backups auf eine Platte legst du in der Oberfläche an

[[sync]]
name = "Dokumente"
local_path = "/mnt/nas/dokumente"
remote_path = "/my-files/Dokumente"   # beim Sync der volle Cloud-Pfad
schedule = "hourly"
trash_days = 30                   # Tage im NAS-Papierkorb, 0 = unbegrenzt

[[photos]]                        # Fotos aus Proton Drive laden
name = "Handyfotos"
local_path = "/mnt/nas/handyfotos"
schedule = "daily 04:00"
```

```bash
backup-hub backup --dry-run          # zeigen, was passieren würde
backup-hub sync --job Dokumente      # einen einzelnen Job ausführen
backup-hub photos                    # Fotos laden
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

Die Tests brauchen kein Konto. Design und Pläne liegen unter `docs/superpowers/`.

## Fremde Bestandteile

Das Image enthält die Schrift Schibsted Grotesk (SIL Open Font License, Text liegt bei). Die
[Proton Drive CLI](https://github.com/ProtonDriveApps/sdk) (MIT-Lizenz) und die
[Filen CLI](https://github.com/FilenCloudDienste/filen-cli) (AGPL-3.0) sind nicht enthalten, Backup Hub lädt sie unverändert von
den Anbietern.
