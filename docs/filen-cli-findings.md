# Filen-CLI — Befunde

## Stand 0.0.36 (2026-12-25)

Quellen: Aufrufe der installierten CLI (nur lesend), Quelltext `FilenCloudDienste/filen-cli` Marke `v0.0.36`, dazu die Pakete
`@filen/webdav` 0.2.67 und `@filen/sdk` 0.3.7. „Quelltext" heißt: gelesen, am echten Konto noch nicht erprobt.

### Bezug und Anmeldung

| Thema | Befund | Beleg |
|---|---|---|
| Bezug | GitHub-Release, Datei `filen-cli-v0.0.36-linux-x64` (117 MB), SHA-256 `be690d94d3310187dc7b4fe46b3e49becfb327c29ac64d49cfe73252c7c3c04a`. Die GitHub-Schnittstelle liefert die Prüfsumme als `digest`. | geprüft |
| Lizenz | AGPL-3.0 | GitHub |
| Prozessor | gebaut mit Bun für `linux-x64` ohne „baseline“-Variante, braucht also AVX2 wie die Proton-CLI | Bau-Skript |
| Eigene Versionsangabe | meldet immer `0.0.0`; die Version steht nur im Dateinamen des Releases | Aufruf |
| Updates | prüft sonst selbst auf neue Versionen, deshalb immer `--skip-update` | Hilfe |
| Datenordner | `FILEN_CLI_DATA_DIR`, sonst `~/.filen-cli`, falls vorhanden, sonst `~/.config/filen-cli` | Hilfe |
| Anmeldung | nur mit E-Mail, Passwort und 2FA-Code, kein Link. Per Umgebung: `FILEN_EMAIL`, `FILEN_PASSWORD`, `FILEN_2FA_CODE` | Hilfe |
| Speichern ohne Schlüsselbund | `export-auth-config` schreibt `.filen-cli-auth-config`: Schlüssel im Klartext, voller Zugriff auf das Konto | Quelltext |
| Rückfragen dabei | erst `… to proceed:` (Antwort `I am aware of the risks`), dann `Choose an export location:` (`1` = Datenordner). Die erste lässt sich über eine Pipe beantworten. Nacheinander senden, erst wenn die Frage erschienen ist. | erste erprobt (mit Abbruch), zweite Quelltext |
| Suchort | `.filen-cli-auth-config` wird **zuerst im Arbeitsordner** gesucht, dann im Datenordner | Quelltext |
| Keine Anmeldung | die CLI fragt nach und **hängt ohne Ende**, auch wenn stdin geschlossen ist | erprobt |

### Einzelbefehle taugen nur begrenzt

- **`ls --json` ist kein gültiges JSON**, sondern die Anzeigeform von JavaScript. Kennung und Prüfsumme fehlen darin.
- Jeder Aufruf kostet etwa 0,5 s.
- `upload DATEI ZIEL` behält das Änderungsdatum und kann leere Dateien (Quelltext).

### WebDAV-Server der CLI

`filen --skip-update webdav --w-user U --w-password P --w-hostname 127.0.0.1 --w-port N`. Bereit nach etwa 0,5 s, ohne Passwort
Antwort 401, fehlender Ordner 404 (alles erprobt). Beendet wird er mit `SIGTERM`; `SIGINT` ignorieren Unterprozesse, wenn eine Shell das
Programm im Hintergrund gestartet hat.

| Thema | Befund | Beleg |
|---|---|---|
| Liste | `PROPFIND`, `Depth: 1`, etwa 0,13 s. Fragt den Inhalt jedes Mal neu ab. Name: `displayname` (URL-kodiert) | erprobt, Quelltext |
| Kennung | `getetag` ist die Kennung der Datei. Jeder Upload vergibt eine neue, Verschieben behält sie | erprobt |
| Prüfsumme | kommt nicht vor | erprobt |
| Zwischenspeicher | `PROPFIND` mit `Depth: 0` antwortet aus dem Speicher des Servers. Direkt nach dem eigenen `PUT` ist das genau die eigene Fassung | Quelltext, passt zum Test |
| Nicht entschlüsselbar | Der Name lautet dann `CANNOT_DECRYPT_NAME_<Kennung>` | Quelltext |
| Upload | `PUT` legt fehlende Ordner an, setzt als Datum aber die Uhrzeit des Uploads. `PROPPATCH` mit `getlastmodified` setzt das echte und behält die Kennung | erprobt |
| **Leere Datei** | `PUT` ohne Inhalt antwortet 201, **lädt aber nichts hoch**: Die Datei lebt nur im Server. Über `filen upload` kommt sie an, mit Datum | Quelltext, Umweg erprobt |
| Kopieren | `COPY` lädt die Datei herunter und wieder hoch | Quelltext |
| Verschieben | `MOVE` braucht `Destination` mit demselben Rechnernamen; belegtes Ziel: 403. Manche Fehler beim Umbenennen verschluckt das SDK, das Ergebnis also nachprüfen | erprobt, Verschlucken Quelltext |
| Löschen | `DELETE` verschiebt in den Papierkorb | Quelltext |
| Groß- und Kleinschreibung | Namen gelten ohne Unterschied als gleich (`toLowerCase`), Pfade sucht der Server aber mit Unterschied. `A.TXT` ersetzt `a.txt` und gibt der Datei den neuen Namen | erprobt |
| Protokoll | schreibt Fehler nach `$HOME/.config/@filen/logs/webdav.log`; die Startmeldung enthält die Mailadresse | Quelltext |

### Test am echten Konto (2026-12-25)

Nur im eigenen Ordner `/backup-hub-test`, alle 46 Prüfungen bestanden, dazu ein langer Upload:

- **Client:** 13 schwierige Namen (Umlaute auch zerlegt, `# ? % " \ [ * {`, Leerzeichen am Rand, Emoji, 200 Zeichen) kommen unverändert an, Inhalt und
  Datum ebenso. Leere Dateien überstehen einen Neustart. Belegtes Ziel wird abgelehnt.
- **Backup:** neu, geändert, gelöscht, zweite Änderung in derselben Sekunde, Versionen laden, wiederherstellen, verlorener Index, Namenszwilling,
  Aufräumen alter Versionen.
- **Sync:** erster Abgleich, beide Richtungen, zwei Konflikte, Namenszwilling und umbenannter Ordner. Beide Seiten danach bytegleich.
- **Papierkorb:** Gelöschtes liegt dort (mit `filen trash list` nachgesehen).
- **Über 5 Minuten:** 70 MB, absichtlich gebremst auf 352 s, bytegleich zurück. Eine wirklich große Datei wurde nicht geprüft.
- **Dauer:** 200 kleine Dateien in 20 Ordnern 54 s, 50 davon geändert (mit Umzug der alten Fassung) 49 s, 21 Ordner auflisten 0,9 s samt Start,
  12 MB hoch 3,5 s und runter 1,1 s.

Offen: die Anmeldung mit E-Mail, Passwort und 2FA samt der bereinigten Anmeldedatei, und der Betrieb im Container.

## Inhalt der Anmeldedatei

`.filen-cli-auth-config` ist die Base64-Fassung der SDK-Einstellungen als JSON. Darin steht auch das **Passwort im Klartext** und der 2FA-Code
(`sdk/dist/node/index.js`, `login()`). Gelesen werden beide Felder nur beim Anmelden; `isLoggedIn()` und `checkAPIKeyValidity()` brauchen
API-Schlüssel, Hauptschlüssel und Schlüsselpaar. Backup Hub entfernt sie deshalb vor dem Speichern (`login._without_password`). Das ist aus
dem Quelltext belegt, am echten Konto noch nicht erprobt. Auch ohne Passwort gibt die Datei vollen Zugriff auf alle Dateien.
`filen logout` löscht diese Datei nicht, es nennt sie nur (Quelltext `auth.ts`); `FilenLogin._forget` löscht sie. Der API-Schlüssel gilt bei Filen
weiter. Eine Passwortänderung liefert einen neuen (`newAPIKey` im SDK), der alte dürfte damit ungültig sein, erprobt ist das nicht.
Bei einem falschen 2FA-Code aus `FILEN_2FA_CODE` meldet die CLI keinen Fehler, sie fragt nach einem neuen.
