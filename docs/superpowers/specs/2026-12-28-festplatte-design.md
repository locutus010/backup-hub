# Offline-Backup auf eine Festplatte

**Anlass:** Ein Backup soll auch auf eine am NAS eingehängte Platte gehen (Unraid: Unassigned Devices, `/mnt/disks/<name>`), eingerichtet wie
ein Backup in die Cloud. Der Nutzer hat den Entwurf am 2026-12-28 freigegeben, mit einer festen Platte je Job.

**Nicht dabei:** Sync auf eine Platte, mehrere Platten im Wechsel für einen Job, Aushängen durch den Container, eigene Verschlüsselung.

**Erwogen:** Momentaufnahmen mit Hardlinks (nicht mit jedem Dateisystem, zweite Technik neben der jetzigen), Archivformat wie Borg oder Restic
(nur mit deren Programm lesbar). Gewählt: die Platte als drittes Ziel hinter `Cloud`, mit normalen Ordnern.

## Auf der Platte

- `.backup-hub-platte.json`: Kennung, entsteht beim Einrichten. Nur an ihr erkennt Backup Hub die Platte, nie am Ordnernamen.
- `backup-hub/aktuell/<job>/…`, `backup-hub/.unfertig/` für angefangene Kopien.
- `backup-hub/alte-versionen/<job>/<zeitpunkt>/…` für Geändertes, `backup-hub/geloeschte-versionen/<job>/<zeitpunkt>/…` für Gelöschtes
  (getrennt seit 2026-12-30 auf Wunsch des Nutzers; vorher lag beides in `alte-versionen`, Älteres bleibt dort, bis es abläuft).

## Verhalten

- **Erkennen:** `/mnt/disks` ist als `/offline` mit Propagation „slave" eingebunden. Eine Platte zählt, wenn ihr Ordner ein Einhängepunkt ist
  und ihre Kennung passt. Fehlt sie, würde sonst in den Arbeitsspeicher des NAS geschrieben.
- **Abgezogen:** Jeder Schritt prüft die Gerätenummer. Wechselt sie, endet der Lauf.
- **Schreiben:** erst nach `.unfertig`, dann `fsync`, dann umbenennen. In den Index kommt nur, was so auf der Platte steht. Überschrieben wird nie.
- **Abgleich:** Vor jedem Lauf zählt der wirkliche Inhalt der Platte. Was dort fehlt oder eine andere Größe hat, wird neu kopiert.
- **Platz:** Vor dem ersten Kopieren geprüft. Reicht er nicht, verschwinden zuerst abgelaufene alte Versionen, sonst endet der Lauf mit einer Meldung.
- **Alte Versionen** werden verschoben statt kopiert. Einen Papierkorb gibt es nicht: Abgelaufenes ist endgültig weg.
- **Zeitplan:** Fehlt die Platte zum Termin, bleibt der Job fällig und startet, sobald sie da ist. Neu ist „Bei jedem Anschließen". Es wird
  scharf, sobald die Platte fehlt. Ein Neustart des Containers mit angeschlossener Platte löst also nichts aus.
