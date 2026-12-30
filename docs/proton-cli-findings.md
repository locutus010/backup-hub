# Proton Drive CLI — Befunde

## Stand 0.9.0 (2026-12-23) — maßgeblich

Quelle: `--help` und lesende Aufrufe der installierten CLI `cli-drive@0.9.0+75612299` mit aktiver
Anmeldung, dazu das am echten Konto getestete Skript `~/claude/proton-sync/proton-mirror.py`.

| Thema | Befund | Beleg |
|---|---|---|
| Upload | `filesystem upload [-f STRATEGY] [-d STRATEGY] [-t] localPath... parentPath`. **`-c/--conflict-strategy` gibt es nicht mehr.** `-f`: `create-new-revision`, `rename`, `replace`, `skip`; `-d`: `merge`, `rename`, `replace`, `skip`. Ohne Strategie fragt die CLI nach. | Hilfe |
| Upload gleicher Inhalt | wird automatisch übersprungen | Hilfe |
| Vorschaubilder | Vor dem Upload erzeugt die CLI für Bilder (JPEG, PNG, GIF, BMP, TIFF, WebP) ein Vorschaubild. Scheitert das, lädt sie die Datei **gar nicht** hoch: `Failed to generate thumbnails (use --skip-thumbnails …)`. Unter Linux trifft das jede TIFF-Datei, dazu leere Dateien und solche ohne Bildinhalt. `upload_many` lädt genau diese mit `-t` nach. | Quelltext der CLI, am echten Konto mit eigenen Dateien getestet (2026-12-30) |
| Download | `filesystem download [-f STRATEGY] [-d STRATEGY] path... localFolder`. `-f`: `rename`, `remove`, `skip`; `-d`: `merge`, `rename`, `remove`, `skip`. | Hilfe |
| Ordner anlegen | `filesystem create-folder parentPath name`, immer nur eine Ebene | Hilfe |
| Verschieben | `filesystem move sourcePath... targetParentPath`; alle Versionen einer Datei bleiben erhalten | Hilfe, Skript-Test |
| Liste | `filesystem list -j path` → JSON-Array. Name: `name.ok` (bool) und `name.value`; `type`: `file`, `folder`, …; Dateigröße: `activeRevision.claimedSize`. Kein Feld `path`. | Aufruf |
| Existenz prüfen | `filesystem info -j path` | Hilfe |
| Speicherverbrauch | `filesystem size -j path` → `{"size": int, "numberOfDescendants": int}`, zählt Papierkorb-Inhalte mit | Aufruf, Hilfe |
| Pfad fehlt | stderr `Node not found: <name>`, Exit 1 | Aufruf |
| Unbekanntes Kommando | Usage-Text, Exit 1 (nicht 2) | Aufruf |
| `/` in Namen | mit Backslash maskieren: `foo\/bar` | Hilfe |
| Dauer | ein `list`-Aufruf etwa 0,75 s | gemessen |

### Test am echten Konto (2026-12-23, Ordner `/my-files/protonback-test`)

- **`move` endet auch bei Fehlern mit Exit 0.** Nur `-j` zeigt es: `[{"uid", "ok": false, "error": …}]`,
  etwa bei belegtem Zielnamen (`NodeWithSameNameExistsValidationError`). Ist schon der Quellpfad falsch,
  kommt Exit 1. `trash -j` antwortet genauso, am echten
  Konto bestätigt: `[{"uid": "…", "ok": true}]`.
- **Download benennt um:** `" \ : ? < > | *` werden lokal zu `_`, ohne Hinweis im Bericht. `a?` und `a*` würden
  sich in einem Aufruf also überschreiben. `download_many` lädt solche Namen einzeln und benennt sie zurück.
  Hochladen, Auflisten und `trash` behalten den Namen.
- **Parallele Aufrufe** können mit `SQLITE_BUSY_RECOVERY` und Exit 1 scheitern (1-mal gesehen, danach 0 von 48).
  `list` wird deshalb wiederholt.

**Sync-Test am 2026-12-23** unter `/my-files/protonback-test/sync`, lokale Seite ein normaler Ordner statt eines
NAS-Shares: Zusammenführen, Änderungen, Löschungen, Konflikte in beide Richtungen, `--dry-run`, Notbremse und
14 schwierige Namen. Danach stimmten Prüfsummen und Ordner auf beiden Seiten überein.
- **Lokale Pfade mit `[`, `*`, `?` oder `{` sind Suchmuster**, Cloud-Pfade nicht. Backslash maskiert
  nicht, Zeichenklassen schon: `[[]`, `[*]`, `[?]`, `[{]`. Nicht möglich sind `{x,y}` und Musterzeichen
  zusammen mit einem Backslash.
- `upload -j` meldet `transferredItems`, `skippedItems`, `failedItems` und `failures: [{name, error}]`;
  bei Fehlern Exit 1, auch wenn andere Dateien im selben Aufruf gelangen.
- Umlaute, Leerzeichen, führender Bindestrich und leere Dateien funktionieren.
- Beim Verschieben ins Archiv bleiben alle Versionen erhalten.
- `create-folder` auf einen vorhandenen Ordner: Exit 1.
- **Dauer kleiner Dateien:** einzeln im Mittel 1,9 s (Median 1,1 s, 10 Messungen), gemeinsam in einem
  Aufruf 0,2 s je Datei (10 und 30 Dateien). Ein neuer Ordner kostet einige Sekunden extra.
  Backup Hub lädt deshalb in Gruppen hoch; ein echter Lauf mit 60 Dateien in einem neuen Ordner
  brauchte rund 25 s.
- Verschwindet eine Datei während eines Gruppen-Uploads, fehlt der JSON-Bericht oder er ist
  unvollständig. Backup Hub wertet dann nichts als gesichert und versucht die Dateien einzeln.

---

### Für Container und Weboberfläche (2026-12-23)

- **`auth login` ohne Desktop** gibt einen Link `https://account.proton.me/desktop/login?…` aus, der auf jedem Gerät
  geöffnet werden kann, und wartet auf das Ergebnis.
- **`PROTON_DRIVE_CREDENTIALS_STORE`** kennt `keychain`, `unsafe_file`, `pass`. Ohne Schlüsselbund geht nur `unsafe_file`.
  Eine vollständige Anmeldung damit ist noch nicht getestet.
- **Schreibgeschütztes System, fremder Benutzer (99:100), leeres `HOME`:** Die CLI legt ihre Ordner selbst an und gibt den Link aus.
- **Ablage mit `unsafe_file`:** `auth-session.json` in `$XDG_DATA_HOME` oder `~/.local/share`, Zwischenspeicher `cache-*.sqlite` in
  `$XDG_CACHE_HOME` oder `~/.cache`, je im Ordner `proton-drive-cli`. `PROTON_DRIVE_CACHE_DIR` ersetzt beides.
- **`auth logout`** löscht nur diese Dateien, die Sitzung bei Proton bleibt bestehen (Programmtext der CLI 0.9.0). Mit gespeicherter
  Sitzung und **ohne Netz bricht es mit Exit 1 ab und lässt die Anmeldung liegen** (erprobt am 2026-12-27 mit erfundener Sitzung in einem
  abgeschotteten Ordner). `proton.forget_login` löscht deshalb selbst nach.
- **Alte Revisionen** kann die CLI weder auflisten noch laden. Deshalb legt Backup Hub eigene Kopien an.
- **`filesystem copy -j`** kopiert mehrere Dateien in der Cloud; Prüfsumme und Änderungszeit bleiben. Belegter Name:
  `ok: false` im JSON bei Exit 0. Fehlende Quelle: Exit 1.
- **Versionsliste mit Prüfsummen:** `https://proton.me/download/drive/cli/version.json`. Die SHA-512 im Dockerfile stimmt
  mit ihr und der hier installierten Datei überein.

### Weboberfläche am echten Konto (2026-12-23/24, Ordner `/my-files/protonback-test/web`)

Bedient über dieselbe Schnittstelle wie der Browser. Vor der CLI lief ein Wächter, der Änderungen außerhalb des
Testordners ablehnt; er musste nie eingreifen.

- **Backup:** Prüfen, drei Läufe mit geänderten und gelöschten Dateien, alle Fassungen geladen (auch mit `a:b?"x"` im
  Namen und 3 MB binär), wiederhergestellt ohne etwas zu überschreiben, abgelaufener Stand weggeräumt.
- **Sync:** beide Richtungen, Notbremse, Freigabe. Eine Löschung mehr als freigegeben hielt den Lauf wieder an.
- **Anhalten und Neustart** mitten im Lauf: Beenden dauerte 12,5 s, danach ging es von selbst weiter, keine Datei doppelt.
- **Gefunden:** Legen Backup und Sync gleichzeitig denselben Oberordner an, meldet `create-folder` dem zweiten
  „existiert bereits". Das gilt jetzt nicht mehr als Fehler.
- **Dauer:** 0,5 bis 1 s je lesendem Aufruf, 1 bis 3 s je Upload-Aufruf. Viele kleine Ordner dauern länger als viele Dateien.
- **Bind-Mounts auf demselben Dateisystem** erkennt `os.path.ismount` nicht. Im Container ist das kein Problem, weil dessen
  Dateisystem ein eigenes ist. Der Fehler ginge ohnehin zur sicheren Seite: Der Job startet nicht.

### Fotos (2026-12-29, nur lesend am echten Konto, dazu der Quelltext in `ProtonDriveApps/sdk`)

- `photo timeline -d -j` liefert alle Fotos und Videos der Zeitleiste mit Name, Größe, SHA-1 und `photo.captureTime` (UTC).
  Rund 100 bis 250 Einträge je Sekunde. Verschwundene Einträge kommen als `{"missingUid": …}`.
- **Live-Photos:** Das Video steht nicht in der Zeitleiste, nur seine Kennung in `photo.relatedPhotoNodeUids` des Bildes. Name und
  Prüfsumme liefert `filesystem info -j /photos/<uid>`.
- `photo download -j -c STRATEGIE /photos/<uid>… ORDNER` lädt nach Kennung und legt alles flach ab. Rund 6 MB/s. Die Dateizeit ist die des Downloads.
- **Gleichnamige Fotos in einem Aufruf gehen kaputt.** Auch mit `-c rename` meldet die CLI alle als übertragen (Exit 0), auf der Platte liegt aber
  eine Datei, teils mit falschem Inhalt. Grund: Die CLI lädt parallel und prüft den Namen vorher. Einzeln stimmt alles.
- **Fehlt eine Kennung,** lädt der ganze Aufruf nichts: `Some items could not be loaded`, Exit 1.

## Historisch: Stand 0.4.6 (2026-07-12)

Überholt, wo es dem Abschnitt oben widerspricht (vor allem Konfliktstrategien und offene Punkte).

Quelle: reale `--help`-Ausgaben des offiziellen `proton-drive`-Binaries (Version `0.4.6+21156f23`,
Drive SDK `js@0.17.3+21156f23`), heruntergeladen von
`https://proton.me/download/drive/cli/0.4.6/linux-x64/proton-drive` (verlinkt von
`https://proton.me/download/drive/cli/index.html`, erreichbar über den offiziellen Download-Hub
https://proton.me/drive/download). Zusätzliche Kontextinfos aus
https://proton.me/blog/proton-drive-cli und https://proton.me/support/drive-cli.

Es wurde **keine Anmeldung durchgeführt** (kein `auth login` ausgeführt). Ein Listing-Aufruf ohne
Session wurde bewusst genutzt, um das Fehlerverhalten bei fehlender Authentifizierung zu
beobachten (`filesystem list / --json` → `You need to login first`, Exit-Code 1) — das ist keine
Login-Operation, sondern zeigt nur den Fehlerpfad.

### Installation

```
mkdir -p ~/.local/bin
curl -sL -A "Mozilla/5.0" \
  "https://proton.me/download/drive/cli/0.4.6/linux-x64/proton-drive" \
  -o ~/.local/bin/proton-drive
chmod +x ~/.local/bin/proton-drive
proton-drive version
# → Proton Drive CLI cli-drive@0.4.6+21156f23
#   Proton Drive SDK js@0.17.3+21156f23
```

Der Download ist ein einzelnes statisch wirkendes ELF-Binary (~112 MB, x86-64, dynamically
linked), kein Paketmanager (apt/snap/brew) nötig. Für arm64 existiert ein analoger Pfad
`.../0.4.6/linux-arm64/proton-drive`; Windows/macOS-Varianten ebenfalls vorhanden (aus
`index.html` extrahiert, nicht getestet).

### Befunde-Tabelle

| Frage | Befund / Annahme | Status |
|---|---|---|
| Binary installiert, Version? | Ja, installiert nach `~/.local/bin/proton-drive`. `proton-drive version` → `Proton Drive CLI cli-drive@0.4.6+21156f23`, `Proton Drive SDK js@0.17.3+21156f23`. Download-URL: `https://proton.me/download/drive/cli/0.4.6/linux-x64/proton-drive`. | bestätigt |
| Listing-Befehl + JSON-Felder? | Befund (Syntax): `filesystem list [-t TYPE] path`, global `-j\|--json` für maschinenlesbare Ausgabe (aus Haupt-Help). `-t/--type` filtert nach `file\|folder\|album\|photo`. Root ist `/my-files`, `/` listet Top-Level-Sektionen (`/my-files`, `/devices`, `/shared-with-me`). Konkrete JSON-Feldnamen (z.B. `name`/`path`/`type`/`size`) sind NICHT verifiziert, da ein echter Listing-Aufruf eine aktive Session erfordert (unser Testaufruf ohne Login scheiterte erwartungsgemäß mit `You need to login first`). Annahme bleibt: `[{"name","path","type","size"}]`. | teilweise bestätigt (Syntax ja, JSON-Schema offen) |
| Upload-Syntax + Conflict-Werte? | Bestätigt: `filesystem upload [-c STRATEGY] [-f STRATEGY] [-d STRATEGY] [-t] localPath... parentPath`. `-c/--conflict-strategy` gilt für Dateien+Ordner, `-f/--file-conflict-strategy` nur Dateien, `-d/--folder-conflict-strategy` nur Ordner. **Werte: `merge`, `keep-both`, `replace`, `skip`** (nicht `overwrite`!). `-t/--skip-thumbnails` optional. Ohne Strategie-Flag fragt die CLI interaktiv nach — für den nicht-interaktiven Wrapper MUSS immer ein `-c/--conflict-strategy`-Wert gesetzt werden. Zielpfad ist `parentPath` (Ordner), nicht Datei. | bestätigt |
| Legt Upload Zielordner automatisch an? | Nicht direkt in der Help-Ausgabe dokumentiert. Annahme: ja, analog zu anderen Cloud-Sync-CLIs (Proton Drive erstellt fehlende Zwischenordner beim Upload automatisch) — nicht verifiziert, da dafür ein echter Upload mit Login nötig wäre. | offen (Annahme beibehalten) |
| Download-Syntax? | Bestätigt: `filesystem download [-c STRATEGY] [-f STRATEGY] [-d STRATEGY] path... localFolder`. Gleiche Conflict-Strategy-Werte wie Upload für `-c`/`-d`; `-f/--file-conflict-strategy` bei Download nur `keep-both\|replace\|skip` (kein `merge`, macht bei Dateien auch keinen Sinn). Proton Docs/Sheets werden beim Download übersprungen (Hinweis in Help-Text). | bestätigt |
| Serverseitiges move/rename vorhanden? | Bestätigt: `filesystem move sourcePath... targetParentPath` existiert als eigenes Kommando ("Moves files and folders. You can move across My files and devices."). Zusätzlich `filesystem rename path newName` als separates Kommando für reines Umbenennen. Beide sind serverseitig (kein lokaler Download+Reupload nötig). Engine-Fallback aus dem Spec ist damit nicht erforderlich. | bestätigt |
| Löschen/Trash-Syntax? | Abweichung von der Annahme: Es gibt **kein Top-Level-Kommando `trash <pfad>`**, sondern `filesystem trash path...` (in den Papierkorb verschieben, nicht permanent). Permanentes Löschen separat: `filesystem delete path...` löscht nur bereits im Papierkorb befindliche Elemente ("Permanently deletes trashed items only"). Zusätzlich `filesystem restore path...` und `filesystem empty-trash`. | bestätigt (Syntax abweichend von Annahme — siehe unten) |
| Session-Prüfung? | Bestätigt: `filesystem list / --json` ohne aktive Session liefert `You need to login first` (stderr, rot eingefärbt) und Exit-Code 1. Damit ist die im Spec angenommene Fehlererkennung per Auth-Fehlertext realistisch umsetzbar. | bestätigt |
| Login-Befehl? | Bestätigt: `auth login` — "Opens a browser to sign in (you can use different device to sign in). Keep the terminal open until authentication completes." Kein Passwort-Prompt im Terminal; Session wird über OS-Credential-Store (libsecret unter Linux, lt. Blogpost) persistiert. Zusätzlich existiert `auth logout`. | bestätigt |

### Wichtige Abweichungen von den Spec-Annahmen (für Task 6 relevant)

1. **Kein Top-Level `trash`-Kommando.** Es muss `filesystem trash <pfad>...` heißen (Subcommand
   unter `filesystem`, nicht eigenständig). Ebenso ist `filesystem delete` (permanent, nur für
   bereits getrashte Items) von `filesystem trash` (in Papierkorb verschieben) zu unterscheiden.
2. **Conflict-Strategy-Werte:** `merge`, `keep-both`, `replace`, `skip` — passt zur Spec-Annahme
   `replace`, aber `merge`/`keep-both` sind zusätzliche Optionen, die der Wrapper ggf. nicht
   braucht, aber kennen sollte (Default-Verhalten ohne Flag ist ein interaktiver Prompt, den der
   Wrapper unbedingt vermeiden muss, indem er `-c` immer explizit setzt).
3. **`--help` ist kein eigenständiges Argument für Gruppen-Kommandos.** `proton-drive filesystem
   --help`, `proton-drive auth --help` und `proton-drive trash --help` scheitern mit
   `Command not found: ... --help` und fallen auf die allgemeine Usage zurück. Hilfetext gibt es
   nur für vollständige Kommandos (`proton-drive filesystem upload --help`,
   `proton-drive auth login --help` usw.). Für Task 6 heißt das: Der Wrapper darf sich nicht auf
   `--help`-Introspektion von Gruppen verlassen, nur auf konkrete Subcommands.
4. **Root-Pfad ist `/my-files`**, nicht `/`. `/` listet nur die Top-Level-Sektionen
   (`/my-files`, `/devices`, `/shared-with-me`). Task 6 sollte Backup-Zielpfade konsequent unter
   `/my-files/...` konstruieren.
5. **Separates `filesystem rename`** existiert zusätzlich zu `filesystem move` — für reines
   Umbenennen ohne Ordnerwechsel ggf. die günstigere Wahl.

### Offene Punkte (nicht verifizierbar ohne Login)

- Exakte JSON-Feldnamen/-Struktur von `filesystem list --json` (Schema).
- Ob `filesystem upload` fehlende Zielordner automatisch anlegt.
- Exakter JSON-Struktur von Fehlermeldungen (ob `--json` auch Fehler strukturiert ausgibt oder nur
  Klartext auf stderr, wie im ungetesteten Fall oben).
- Verhalten von `filesystem move`/`filesystem trash` bei JSON-Output (Rückgabewerte).

Diese Punkte erfordern einen echten Proton-Account mit aktiver Session und sind bewusst nicht im
Rahmen dieser Aufgabe verifiziert worden (Vorgabe: keine Login-Operationen). Task 6 sollte beim
ersten echten Login-Testlauf gegen einen Test-Account diese Punkte nachverifizieren.
