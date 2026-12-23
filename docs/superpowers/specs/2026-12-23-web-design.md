# protonback im Browser, als Docker auf dem NAS: Design

Stand 2026-12-23. Ersetzt die geplante Terminal-Oberfläche (Etappe 2 im Design vom 2026-07-12) und dessen
Festlegung „kein Laufmodus auf dem Unraid selbst".

## Worum es geht

Der Nutzer will Backup- und Sync-Jobs im Browser anlegen, zeitlich planen, prüfen, sofort starten und den Inhalt
samt alter Versionen sehen. Das Ganze läuft später als Docker-Container direkt auf seinem NAS (Unraid) und ist
mit einem Passwort geschützt. Es soll schön aussehen und wenig Mühe machen.

**Ziele**
- Alles Alltägliche geht ohne Terminal: Proton verbinden, Jobs, Zeitpläne, Läufe, Dateien, Versionen.
- Alte Fassungen gesicherter Dateien sind sichtbar, ladbar und wiederherstellbar.
- Die Schutzregeln von Backup und Sync gelten unverändert. Die Oberfläche kann sie nicht umgehen.

**Nicht dabei:** mehrere Benutzer, mehrere Proton-Konten, eigenes HTTPS, Zugriff aus dem Internet, Hochladen oder
Löschen einzelner Cloud-Dateien über die Oberfläche, Statistik.

**Gescheitert wäre es**, wenn ein Klick Daten löscht, ohne dass vorher klar war, welche, oder wenn ein fehlendes
NAS-Verzeichnis im Container als „alles gelöscht" gilt.

## Was geprüft ist (2026-12-23, CLI 0.9.0)

| Frage | Ergebnis |
|---|---|
| Anmeldung ohne Desktop | `auth login` gibt einen Link aus, der auf jedem Gerät geöffnet werden kann, und wartet |
| Sitzung ohne Schlüsselbund | `PROTON_DRIVE_CREDENTIALS_STORE=unsafe_file` (weitere Werte: `keychain`, `pass`) |
| Alte Proton-Revisionen | über die CLI weder auflistbar noch ladbar |
| Eigene Versionen | `filesystem copy -j` kopiert in der Cloud mehrere Dateien auf einmal; Prüfsumme und Änderungszeit bleiben. Fehler bei belegtem Namen nur im JSON (Exit 0) |

Noch nicht geprüft: eine vollständig abgeschlossene Anmeldung mit `unsafe_file` und das fertige Docker-Image. Beides
braucht den Nutzer (Proton-Anmeldung, Docker-Rechte).

## Ansätze

**Versionen**
- **Eigene Kopien in der Cloud (gewählt):** sichtbar und wiederherstellbar, Aufbewahrung selbst bestimmt; belegt Speicher.
- Nur Änderungszeitpunkte anzeigen: billig, aber nichts wiederherstellbar.
- Proton-Schnittstelle ohne CLI: echte Revisionen, aber eigene Anmeldung und Verschlüsselung nötig.

**Technik**
- **Webserver aus der Python-Standardbibliothek, Oberfläche als HTML, CSS und JavaScript ohne Bausystem (gewählt):**
  keine neuen Abhängigkeiten, kleines Image, passt zur Größe des Projekts.
- FastAPI mit React: bequemer bei großen Oberflächen, bringt aber viele Pakete und einen Bauschritt.
- Vorhandene Oberfläche (Unraid-Plugin, Duplicati): kein Proton-Zugang über die offizielle CLI.

**Zeitpläne**
- **Im Dienst selbst (gewählt):** Im Container gibt es kein systemd.
- systemd-Timer daneben weiterführen: zwei Planer für dieselben Jobs. `protonback timer` entfällt deshalb; er war noch
  nirgends eingerichtet.

## Was man sieht

Drei Bereiche: **Jobs**, **Dateien**, **Läufe**, dazu **Einstellungen**. Der im Gespräch gezeigte Entwurf gilt: Jeder Job ist
eine Strecke vom NAS-Ordner zum Cloud-Ordner, grün mit einem Pfeil für Backup, blau mit zwei Pfeilen für Sync. Oben
steht in einem Satz, ob alles in Ordnung ist. Hell und dunkel, auch am Handy bedienbar.

**Erster Start:** Passwort festlegen → mit Proton verbinden → ersten Job anlegen.

**Jobs**
- Anlegen, ändern, pausieren, entfernen. Entfernen löscht nur den Job, nie Dateien; das steht im Dialog.
- Felder: Name, Art, NAS-Ordner und Cloud-Ordner (beide zum Durchklicken), Zeitplan, beim Backup die Aufbewahrung.
- Zeitplan: stündlich, täglich um, wöchentlich am … um, nur von Hand.
- **Prüfen** zeigt je Aktion die betroffenen Dateien und ändert nichts. Neu auch fürs Backup.
- **Jetzt starten** mit Fortschritt und mitlaufendem Log. **Anhalten** beendet nach der laufenden Gruppe.
- **Notbremse:** Der Job zeigt „Angehalten: 64 von 210 Dateien würden gelöscht" mit Liste. Bestätigt wird genau diese
  Liste: Hat sie sich bis zum Klick verändert, hält der Lauf erneut an.

**Dateien**
- Job wählen, durch die Ordner klicken. Beim Backup rechts die Versionen: aktuell, ältere, gelöschte Dateien.
- **Herunterladen** jeder Version im Browser.
- **Wiederherstellen** legt die Version auf dem NAS neben das Original, etwa `Brief (Stand 2026-12-19 03-00).txt`. Es wird nie
  etwas überschrieben. Ist der NAS-Ordner nur lesbar eingebunden, bleibt nur das Herunterladen.
- Beim Sync: der aktuelle Stand, dazu Konflikte und der NAS-Papierkorb mit „Zurücklegen".

**Läufe:** Verlauf aller Jobs mit Ergebnis in Worten, Dauer und Log.

**Einstellungen:** Proton-Verbindung (verbunden, abgelaufen, neu verbinden), Passwort ändern, Archivordner.

## Verhalten

**Versionen beim Backup.** Bevor eine Gruppe geänderter Dateien hochgeladen wird, kopiert protonback deren alten Stand nach
`<archiv>/<cloud-ordner des jobs>/<zeitpunkt>/<pfad>`. Dorthin wandern künftig auch gelöschte Dateien (bisher
`<archiv>/<zeitpunkt>/<ordner>/…`; umstellen kostet nichts, da noch kein echtes Backup läuft). Scheitert die Kopie, wird die
Datei in diesem Lauf nicht hochgeladen und als Fehler gemeldet, denn sonst ginge die alte Fassung verloren. Fehlt die Datei
in der Cloud, gibt es nichts zu kopieren.

Vor jeder Gruppe wird der Zielordner einmal aufgelistet. Ist der Inhalt laut Prüfsumme schon gleich, wird weder kopiert noch
hochgeladen, nur der Index nachgetragen. Sonst würde ein verlorener Index jede Datei doppelt ablegen.

Aufgeräumt wird je Job nach seiner Aufbewahrungsdauer (Standard 90 Tage, 0 = unbegrenzt): Abgelaufene Zeitpunkt-Ordner
wandern in den Proton-Papierkorb. Eine Tabelle `versions` merkt sich Job, Pfad, wann diese Fassung gesichert und wann sie abgelöst wurde, Größe, Art
(geändert, gelöscht) und Archivpfad. Versionen gibt es ab Einführung, nicht rückwirkend.

**Zeitplan.** Ein Hintergrundfaden prüft jede halbe Minute, welcher Job fällig ist. Ein verpasster Termin wird nach dem Start
genau einmal nachgeholt. Backups laufen nacheinander, Syncs ebenso, beide Arten dürfen gleichzeitig laufen (heutige Locks).
Schlägt ein Backup fehl, folgen wie bisher höchstens drei weitere Versuche im Abstand von zehn Minuten. Es gilt die Zeitzone
des Containers (`TZ`). Beim Stoppen des Containers endet ein Lauf sauber nach der laufenden Gruppe; wird er hart beendet, setzt
der nächste fort.

**Läufe je Job.** Bisher gilt ein Lauf für alle Quellen gemeinsam, künftig für genau einen Job. `protonback backup` und `sync`
gibt es weiter, mit `--job NAME` für einen einzelnen. Konfigurationen im alten Format werden gelesen; ihre Jobs stehen dann auf
„nur von Hand", damit nichts ungefragt startet. Der Name eines Jobs lässt sich später ändern, sein Ordnername im Archiv bleibt.

**NAS-Ordner im Container.** Alles liegt unter `/nas` (`PROTONBACK_NAS_ROOT`). Jobs dürfen nur Ordner darunter verwenden. Die
Mount-Prüfung verlangt, dass der Ordner selbst oder ein Ordner darüber bis einschließlich `/nas` wirklich eingebunden ist.
Zusätzlich gilt weiter: Eine leere Seite bricht ab. Dateien, die der Sync aufs NAS schreibt, gehören dem Benutzer des
Containers, auf Unraid `99:100`.

**Meldungen.** Im Container gibt es keine Desktop-Benachrichtigung. Die Oberfläche zeigt offene Probleme oben an, bis der Job
wieder erfolgreich lief. Benachrichtigung per Mail oder Handy ist nicht dabei.

## Sicherheit

- **Passwort:** beim ersten Aufruf festgelegt, mindestens 10 Zeichen, gespeichert als scrypt-Hash. Damit niemand im Heimnetz
  schneller ist, verlangt dieser Schritt einen Einmalcode aus dem Container-Log. Vergessen: `protonback password` im Container.
- **Anmeldung:** zufälliges Sitzungs-Cookie (`HttpOnly`, `SameSite=Strict`), 30 Tage gültig, nach Neustart weiter gültig. Ein
  neues Passwort beendet alle Sitzungen. Nach fünf Fehlversuchen wächst die Wartezeit.
- **Fremde Webseiten** können nichts auslösen: Jede Änderung prüft zusätzlich die Herkunft (`Origin`). Strenge
  Content-Security-Policy, keine externen Schriften oder Skripte. Datei- und Ordnernamen werden nie als HTML eingesetzt.
- **Pfade** werden aufgelöst und müssen unter `/nas` beziehungsweise im Cloud-Ordner des Jobs liegen, auch über Symlinks.
- **Heruntergeladenes** kommt immer als Anhang, nie als Seite im Browser.
- **HTTP ohne Verschlüsselung** ist nur fürs Heimnetz gedacht. Von außen nur über VPN oder einen Reverse-Proxy mit HTTPS.
- **Die Proton-Sitzung liegt unverschlüsselt im Config-Ordner.** Wer ihn lesen kann, kommt an das ganze Drive. Der Ordner wird
  mit `0700` angelegt, und README und Oberfläche sagen es deutlich. `pass` brächte nichts, der Schlüssel läge daneben.

## Docker

- Image auf Basis `python:3.13-slim`, Proton-CLI in fester Version mit geprüfter Prüfsumme von proton.me. Nur x86-64.
- `/config` für Konfiguration, Index, Logs, Proton-Sitzung und CLI-Cache; `/nas` für die Shares. Reine Backup-Ordner können
  nur lesbar eingebunden werden, Sync braucht Schreibrecht.
- Läuft ohne root (`user: 99:100`), Port 8765, eingebauter Gesundheitscheck.
- Mitgeliefert: `Dockerfile`, `compose.yaml` und eine Unraid-Anleitung im README.
- Gebaut wird lokal auf dem NAS. Veröffentlicht wird nichts.

## Bausteine

| Datei | Aufgabe |
|---|---|
| `config.py` | Jobs mit Zeitplan, Pause, Aufbewahrung; altes Format lesen |
| `schedule.py` (neu) | wann ist ein Job fällig; reine Rechnung ohne Uhr und Threads |
| `engine.py`, `proton.py`, `db.py` | Kopie vor Überschreiben, Probelauf, Anhalten, Tabelle `versions`, `copy_many` |
| `service.py` (neu) | Warteschlangen, Planer, laufende Läufe, Anhalten |
| `browse.py` (neu) | Dateien und Versionen auflisten, laden, wiederherstellen |
| `login.py` (neu) | `auth login` starten, Link lesen, Ergebnis melden |
| `web/` (neu) | Server, Anmeldung, JSON-Schnittstelle, Oberfläche |
| `scheduler.py` | entfällt, ebenso die Abhängigkeit `textual` |

## Etappen

1. **Kern:** Jobs mit eigenem Zeitplan, Versionen, Probelauf fürs Backup, Planer. Alles ohne Oberfläche testbar.
2. **Oberfläche:** Anmeldung, Jobs, Läufe, Proton verbinden.
3. **Dateien:** Durchklicken, Versionen, Herunterladen, Wiederherstellen.
4. **Docker:** Image, Anleitung, Test auf dem NAS zusammen mit dem Nutzer.

## Tests

Wie bisher ohne echtes Konto, mit der nachgebauten CLI (neu: `copy`, `auth login`). Dazu: Zeitplan über Mitternacht und
Zeitumstellung; Kopie scheitert → kein Upload; Zugriff ohne Anmeldung auf jede Adresse; fremde Herkunft; Pfade mit `..` und
Symlinks; Dateinamen mit HTML; geänderte Löschliste bei der Notbremse. Die Oberfläche wird im Browser hell, dunkel und in
Handybreite geprüft. Danach Echttest im Testordner und auf dem NAS, jeweils erst nach Zustimmung.

## Festlegungen, die der Nutzer noch kippen kann

- Aufbewahrung 90 Tage je Job; Wiederherstellen legt daneben statt zu ersetzen.
- Einmalcode aus dem Log beim allerersten Aufruf.
- systemd-Timer und Terminal-Oberfläche entfallen.
- Port 8765, Bau des Images auf dem NAS.
