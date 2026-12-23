# protonback sync — Design

**Datum:** 2026-12-23 · **Status:** Entwurf vom Nutzer im Gespräch freigegeben („beide behalten" bei Konflikten)

## Absicht

Neben dem Backup soll es einen reinen Sync geben: NAS-Ordner und Proton-Ordner sind gleichberechtigt,
jede Änderung und jede Löschung wird auf der anderen Seite übernommen, ohne Archiv in der Cloud.
Vermuteter Zweck: dieselben Dateien am NAS und unterwegs über Proton bearbeiten.

- **Ziele:** beide Seiten gleich halten; kein stiller Datenverlust; das Backup bleibt unverändert und Standard.
- **Nicht-Ziele:** Echtzeit-Sync, Zusammenführen von Dateiinhalten, Sync mehrerer Rechner untereinander, Erkennen
  von Umbenennungen (zählt als gelöscht und neu).
- **Darf nie passieren:** Eine Seite wird geleert, weil die andere nicht lesbar, nicht eingehängt oder
  unvollständig aufgelistet war.

## Bedienung

| Befehl | Wirkung |
|---|---|
| `protonback`, `protonback backup` | Backup wie bisher (`run` bleibt als Zweitname) |
| `protonback sync` | alle Sync-Ordner abgleichen |
| `protonback sync --dry-run` | nur anzeigen, nichts ändern, nichts merken |
| `protonback sync --force` | die Notbremse für diesen Lauf übergehen |
| `protonback timer` | Timer für alles einrichten, was konfiguriert ist |

```toml
[general]
sync_schedule = "hourly"

[[sync]]
name = "dokumente"
local_path = "/mnt/nas/dokumente"
remote_path = "/my-files/Dokumente"   # voller Cloud-Pfad
require_mount = true
```

## Ablauf je Sync-Ordner

1. Preflight wie beim Backup: Mount, Anmeldung, Netz.
2. Beide Seiten vollständig auflisten. Die Cloud wird mit vier gleichzeitigen `list`-Aufrufen durchlaufen.
3. Jede Datei mit dem **gemerkten Stand** des letzten erfolgreichen Abgleichs vergleichen und entscheiden.
4. Notbremse prüfen. Erst wenn alle Ordner geprüft sind, beginnt die erste Änderung.
5. Ausführen in der Reihenfolge Konflikte, Uploads, Downloads, Löschungen, leere Ordner. Nach jeder
   erledigten Datei oder Gruppe den gemerkten Stand speichern.

### Entscheidungen

| NAS | Cloud | Aktion |
|---|---|---|
| neu oder geändert | unverändert oder fehlt ohne Vorgeschichte | hochladen |
| unverändert oder fehlt ohne Vorgeschichte | neu oder geändert | herunterladen |
| geändert | gelöscht | hochladen (die Änderung gewinnt) |
| gelöscht | geändert | herunterladen (die Änderung gewinnt) |
| gelöscht | unverändert | in den Proton-Papierkorb |
| unverändert | gelöscht | in den NAS-Papierkorb |
| beide geändert oder beide neu, gleicher Inhalt | | nur merken |
| beide geändert oder beide neu, anderer Inhalt | | Konflikt: beide behalten |

Ohne gemerkten Stand (erster Lauf) kann daraus nie eine Löschung entstehen. Verglichen wird der Inhalt per SHA1.
Lokal wird nur neu gerechnet, wenn sich Größe oder Änderungszeit unterscheiden. Fehlt in der Cloud die
Prüfsumme, dient die Kennung der Version als Merkmal; bei gleicher Größe wird die Datei zum Vergleich geladen.

### Konflikt

Die Datei mit der neueren Änderungszeit behält den Namen, die andere wird
`Brief (Konflikt 2026-12-23).txt`, bei belegtem Namen `… 2`, `… 3`. Beide liegen danach auf beiden Seiten.

### Löschen und Überschreiben

- **Cloud:** `filesystem trash`. Der Papierkorb belegt Platz, bis der Nutzer ihn leert; das Tool leert ihn nie.
- **NAS:** Verschieben nach `<sync-ordner>/.protonback/papierkorb/JJJJ-MM-TT_HH-MM-SS/<pfad>`; nach 30 Tagen
  endgültig gelöscht.
- **Geänderte Dateien** werden in der Cloud eine neue Version. Ganz ohne Rest kann die CLI nicht überschreiben:
  Die Alternative legt die alte Datei in den Papierkorb. Versionen laufen dagegen von selbst ab. Ein
  Überschreiben auf dem NAS braucht keinen Papierkorb, der alte Inhalt ist die vorige Cloud-Version.
- **Ordner:** Ein leerer Ordner wird auf der anderen Seite angelegt. Ein auf einer Seite gelöschter Ordner wird auf
  der anderen nur entfernt, wenn er dort nach allen Dateiaktionen leer ist.

## Schutzregeln

- **Notbremse:** mehr als 50 Löschungen, oder mehr als 20 % der gemerkten Dateien bei mehr als 10 Löschungen →
  der ganze Lauf endet ohne jede Änderung, bis `--force` kommt. Die Untergrenze von 10 ist eine Festlegung des
  Entwurfs: Sonst stoppt ein Ordner mit fünf Dateien bei jeder zweiten Löschung.
- **Leer oder weg:** Ist eine Seite leer oder fehlt der Cloud-Ordner, obwohl Dateien gemerkt sind, bricht der Lauf ab.
  Das gilt auch mit `--force`.
- **Unklar ist nicht gelöscht:** Symlinks, Sonderdateien, nicht entschlüsselbare Namen, doppelte Namen, Proton Docs
  und Sheets sowie Namen mit `/` oder `..` werden übersprungen. Für ihren Pfad und alles darunter gibt es keine
  Aktion. Ist in einem Cloud-Ordner ein Name nicht entschlüsselbar, wird in diesem Ordner nichts gelöscht.
- **Downloads** gehen erst in `.protonback/tmp`, werden per SHA1 geprüft und dann an ihren Platz geschoben. Hat
  sich die lokale Datei seit dem Auflisten geändert oder liegt dort plötzlich etwas, bleibt sie unberührt und zählt
  als Fehler. Das Änderungsdatum aus der Cloud wird übernommen.
- **Direkt vor jeder Löschung** wird noch einmal nachgesehen: Eine inzwischen geänderte NAS-Datei kommt nicht in den
  Papierkorb, und ist eine gelöschte Datei auf dem NAS wieder da, bleibt die Cloud-Datei liegen.
- **NAS während des Laufs ausgehängt:** Der Lauf endet sofort. Sonst landeten Downloads im leeren Mountpunkt und
  gälten beim nächsten Mal als auf dem NAS gelöscht.
- **Namen** werden für den Vergleich nach Unicode NFC vereinheitlicht, damit `ä` aus verschiedenen Systemen gleich ist.
- **Getrennt vom Backup:** Cloud-Ziele von Sync, Backup und Archiv dürfen sich nicht überschneiden, lokale
  Sync-Ordner nicht untereinander. Das Backup lässt `.protonback`-Ordner aus.
- Backup und Sync haben eigene Sperren, damit ein tagelanges Backup den Sync nicht blockiert.
- Ändert sich `local_path` oder `remote_path`, beginnt ein neuer erster Lauf ohne Löschungen.

## Wege, die zur Wahl standen

1. **Eigener Zustand plus Vollvergleich (gewählt):** funktioniert mit der CLI, erkennt Löschungen sicher. Preis: ein
   Aufruf je Cloud-Ordner, bei 1.000 Ordnern etwa 11 Minuten, also eher stündlich als sofort.
2. **Zwei Einweg-Läufe nacheinander:** weniger Code, kann aber „neu hier" nicht von „dort gelöscht" unterscheiden.
   Gelöschtes käme zurück. Verworfen.
3. **`rclone bisync` mit Proton-Backend:** kein eigener Sync-Code, aber eine zweite, inoffizielle Anmeldung neben
   der CLI. Hier nicht geprüft, passt nicht zur Vorgabe „offizielle CLI".

Bei Konflikten stand „die neuere gewinnt" zur Wahl; der Nutzer hat „beide behalten" gewählt.

## Meldungen

Status, Log und Historie wie beim Backup, mit Zählern für hochgeladen, heruntergeladen, gelöscht (NAS/Cloud), Konflikte
und Fehler. Logdateien werden nach 30 Tagen gelöscht. Weil der Sync stündlich läuft, kommt eine Benachrichtigung nur, wenn sich die Meldung gegenüber dem
vorigen Sync-Lauf geändert hat, und immer bei neuen Konflikten.

## Bekannte Grenzen

- Ändert jemand eine Cloud-Datei in den Minuten zwischen Auflisten und Hochladen, wird sie überschrieben; ihre Fassung
  bleibt als Version erhalten.
- Unterscheiden sich Cloud-Namen nur in Groß- und Kleinschreibung, scheitert auf SMB die zweite Datei und wird gemeldet.
- Namen, die die CLI nicht hochladen kann (siehe README), bleiben nur auf dem NAS und werden gemeldet.
