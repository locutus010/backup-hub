# Filen neben Proton Drive, CLIs außerhalb des Images: Design

Stand 2026-12-25. Grundlage: [Befunde zur Filen-CLI](../../filen-cli-findings.md), [Weboberfläche](2026-12-23-web-design.md),
[Sync](2026-12-23-sync-design.md). Der Nutzer hat Ansatz und Verhalten am 2026-12-25 freigegeben.

## Ziel

Jeder Job kann nach Proton Drive oder nach Filen gehen. Die CLIs beider Anbieter liegen nicht mehr im Docker-Image, sondern bei den
übrigen dauerhaften Daten unter `/config`, damit sie sich unabhängig vom Image erneuern lassen.

**Nicht dabei:** ein Job mit zwei Zielen, Umzug eines Jobs zwischen Anbietern, mehrere Konten je Anbieter, eigenes HTTPS, automatische
CLI-Updates, weitere Anbieter.

**Darf nicht passieren:** Ein bestehender Proton-Job verhält sich anders oder beginnt von vorn. Eine Datei geht verloren, weil Filen Namen,
leere Dateien oder Prüfsummen anders behandelt.

## Ansätze

1. **WebDAV-Server der Filen-CLI (gewählt).** Backup Hub startet ihn je Lauf und spricht ihn mit der Standardbibliothek an. Verlässliche
   Listen mit Kennung je Fassung, ein Prozess für alle Dateien.
2. **Einzelne Filen-Befehle.** Näher an der Proton-Anbindung, aber die JSON-Ausgabe ist kaputt, und die Kennung fehlt. Der Sync könnte
   Änderungen in der Cloud nicht sicher erkennen.
3. **`filen sync`.** Kein Archiv, keine Notbremse, keine Vorschau. Damit fielen die Sicherungen weg, die Backup Hub ausmachen.

## Anbieter je Job

- Jeder Job hat ein Feld `cloud`: `proton` oder `filen`. Fehlt es, gilt `proton`; bestehende Jobs laufen unverändert weiter.
- Beim Anlegen wählst du den Anbieter, danach ist er fest. Ein Wechsel würde den gemerkten Stand gegen eine andere Cloud vergleichen und
  Dateien fälschlich als gelöscht werten.
- Backup-Ordner und Archiv gibt es je Anbieter. Proton behält seine Einstellung, Filen beginnt mit `/backup/nas` und `/backup/archive`.
  Seit 2026-12-30 liegen bei beiden Geändertes und Gelöschtes getrennt, siehe `2026-12-30-archiv-getrennt-design.md`.
- Cloud-Pfade beginnen bei Proton mit `/my-files/`, bei Filen mit `/`. Überschneidungen werden nur innerhalb eines Anbieters geprüft, bei
  Filen ohne Rücksicht auf Groß- und Kleinschreibung.
- Der gemerkte Stand von Filen-Jobs trägt die Vorsilbe `filen:`, damit gleiche Pfade beider Anbieter nie denselben Eintrag treffen.

## CLIs unter `/config`

```
/config/cli/proton/0.9.0/proton-drive      /config/cli/filen/0.0.36/filen
/config/cli/proton/aktiv -> 0.9.0          /config/cli/filen/aktiv -> 0.0.36
```

- **Laden nur auf Klick**, vom Anbieter selbst: `proton.me` und die GitHub-Releases von Filen. Backup Hub fragt nie von allein nach
  neuen Versionen.
- **Angeboten wird zuerst die getestete Version.** Ihre Prüfsumme steht fest im Code.
- **„Nach neuer Version suchen"** nennt die neueste. Ihre Prüfsumme kommt vom Anbieter selbst und schützt deshalb nur vor beschädigten
  Downloads, nicht vor einer gekaperten Quelle. Die Oberfläche sagt dazu, dass Backup Hub mit ihr nicht getestet ist.
- Geladen wird in eine Zwischendatei, dann geprüft, ausführbar gemacht, probeweise gestartet und erst danach umgeschaltet. Scheitert etwas,
  bleibt die bisherige Version aktiv.
- Die vorige Version bleibt liegen, „Zurück zur vorigen Version" schaltet um. Ältere werden entfernt. Während ein Job des Anbieters
  läuft, ist Umschalten gesperrt.
- Reihenfolge der Suche: `PROTON_DRIVE_CLI`/`FILEN_CLI`, dann `/config/cli`, dann eine vorhandene Installation auf dem Rechner. Für den
  Betrieb ohne Container ändert sich also nichts.
- Fehlt die CLI, brechen Jobs des Anbieters mit klarer Meldung ab, bevor sie etwas ändern. **Nach dem Update auf dieses Image muss die
  Proton-CLI einmal geladen werden**; die Anmeldung bleibt erhalten.

## Anmeldung bei Filen

- **In der Oberfläche:** E-Mail, Passwort, 2FA-Code (freiwillig). Darüber steht der Hinweis, dass die Eingaben ohne HTTPS unverschlüsselt durchs Heimnetz
  gehen.
- **Im Terminal:** `docker exec -it backup-hub backup-hub login filen` fragt dasselbe ab.
- Beide Wege geben die Daten der CLI als Umgebungsvariablen, nie als Argument. Backup Hub speichert und protokolliert das Passwort nicht und
  gibt auch keine Rohausgabe der CLI weiter.
- Die Anmeldung entsteht in einem Zwischenordner und ersetzt die alte erst, wenn sie gelungen ist. Sie liegt mit Rechten `0600` unter
  `/config/filen` und ist wie die von Proton nicht verschlüsselt: Wer sie lesen kann, hat vollen Zugriff auf das Konto.
- Ohne gespeicherte Anmeldung startet Backup Hub die CLI gar nicht erst, denn sie würde ohne Ende warten.

## Was bei Filen anders läuft

**Verbindung.** Jeder Lauf und jede Anfrage der Oberfläche startet einen eigenen WebDAV-Server auf `127.0.0.1`, mit freiem Port und neuem
Zufallspasswort, und beendet ihn danach. So beginnt jeder Lauf ohne alten Zwischenspeicher.

**Hochladen.** Nicht leere Dateien per `PUT`, danach das echte Änderungsdatum setzen. Leere Dateien über `filen upload`, weil `PUT` sie
verschluckt. Nach jedem Upload fragt Backup Hub Kennung und Größe ab; stimmt die Größe nicht, gilt die Datei als nicht gesichert.
Scheitert nur das Datum, bleibt der Upload gültig und das Log nennt es.

**Backup, alte Fassungen.** Kopieren hieße herunterladen und wieder hochladen. Deshalb wird die alte Datei ins Archiv verschoben, dann die neue
hochgeladen. Dazwischen liegt sie nur im Archiv. Scheitert das Verschieben, wird nicht hochgeladen.

**Backup, schon vorhandene Datei.** Ohne Prüfsumme gilt sie als dieselbe, wenn Größe und Änderungsdatum (auf 1 Sekunde) stimmen, also nach
derselben Regel, nach der das Backup Änderungen auf dem NAS erkennt.

**Sync.** Ob sich eine Datei in der Cloud geändert hat, zeigt ihre Kennung. Liegt eine Datei beim ersten Abgleich auf beiden Seiten in
gleicher Größe, wird sie einmal zum Vergleich geladen; bei anderer Größe ist es ein Konflikt, beide Fassungen bleiben.

**Groß- und Kleinschreibung.**
- Backup: Unterscheiden sich Pfade nur darin, wird einer gesichert: der schon gesicherte, sonst der alphabetisch erste. Die anderen
  meldet der Lauf als Fehler.
- Sync: Pfade, die sich auf den beiden Seiten oder untereinander nur darin unterscheiden, werden ausgelassen und im Log genannt, nichts
  daran wird geändert oder gelöscht.
- Cloud-Ordner sucht Backup Hub ohne Unterschied. Heißt ein Ordner in der Cloud `fotos` und auf dem NAS `Fotos`, gilt er als derselbe.

**Nicht entschlüsselbare Namen** gelten wie bei Proton als vorhanden, aber unklar. Sie lösen nie eine Löschung aus.

**Laden.** Die Länge wird geprüft, eine Prüfsumme gibt es nicht. Den Inhalt sichert die Verschlüsselung von Filen selbst ab.

## Oberfläche

- **Job-Formular:** neues Feld „Cloud", nur beim Anlegen. Beschriftungen, Vorschlag und Ordnerauswahl folgen dem Anbieter. Fehlt dort CLI
  oder Anmeldung, steht das am Feld, Speichern geht trotzdem.
- **Übersicht:** Jeder Job nennt seinen Anbieter. Die Warnung „nicht verbunden" erscheint nur für Anbieter, die ein Job benutzt.
- **Einstellungen:** je Anbieter ein Bereich mit CLI-Version, Anmeldung, Backup-Ordner und Archiv. Ist noch keine CLI da, steht dort nur
  der Knopf zum Laden.
- Der Hinweis „kein offizielles Programm von …" gilt künftig für Proton und Filen.

## Docker

Das Image enthält keine CLI mehr, also auch nicht die Lizenzdatei von Proton. Neu ist `FILEN_CLI_DATA_DIR=/config/filen`. `/config` muss
Programme ausführen dürfen; ist es mit `noexec` eingebunden, sagt das die Meldung beim Laden. Beide CLIs brauchen AVX2. Neue Version:
**0.2.0**. Das Image bleibt nur für amd64.

## Aufbau im Code

```
providers.py                 ← wählt den Client eines Jobs
proton.py · filen.py         ← je ein Client
clis.py                      ← CLIs finden, laden, umschalten
cloud.py                     ← gemeinsame Schnittstelle, Fehler, Eigenschaften der Anbieter
```

`engine`, `syncer`, `trees`, `browse` und `api` kennen nur `cloud.py`. Bisher lesen sie das Rohformat der Proton-CLI; das wandelt künftig
`proton.py` um.

## Prüfen

- Eine Fake-Filen-CLI bildet die belegten Eigenheiten nach: verschluckte leere Dateien, neue Kennung je Upload, Namen ohne Groß- und
  Kleinschreibung, belegtes Ziel, Hängen ohne Anmeldung. Tests brauchen kein Konto und laden nichts aus dem Internet.
- Die Zufallstests für Backup und Sync laufen für beide Anbieter.
- Der Bau auf GitHub lädt beide echten CLIs in den Container und startet sie, ohne Anmeldung.
- Der Test am echten Filen-Konto läuft nur im Ordner `/backup-hub-test` und erst nach Freigabe. Papierkorb und fremde Dateien bleiben
  unberührt.
