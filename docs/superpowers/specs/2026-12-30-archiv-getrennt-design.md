# Geändertes und Gelöschtes getrennt ablegen

**Anlass:** Der Nutzer will im Backup auf einen Blick sehen, was auf dem NAS gelöscht wurde. Zuerst für die Festplatte gebaut (0.9.1), dann auf
seinen Wunsch auch für Proton Drive und Filen.

- `alte-versionen/<job>/<zeitpunkt>/…`: frühere Fassungen geänderter Dateien (`archive_root`).
- `geloeschte-versionen/<job>/<zeitpunkt>/…`: auf dem NAS Gelöschtes (`deleted_root`).
- Die Aufbewahrung je Job gilt für beides. Bei Proton und Filen sind beide Ordner in den Einstellungen änderbar, auf der Platte fest.

**Umstieg:** Fehlt `deleted_root` in der Config, stammt sie von vor der Trennung. Aus der alten Vorgabe `…/backup/archive` wird dann
`…/backup/alte-versionen`, ein selbst gewählter Ordner bleibt, `geloeschte-versionen` kommt daneben. Verschoben wird in der Cloud nichts: Die Tabelle
`versions` kennt den vollen Pfad jeder Fassung, deshalb bleibt sie erreichbar.

**Aufräumen:** Am jetzigen Ort läuft alles ab, was einen Zeitpunkt als Namen trägt. An einem früheren Ort nur, was der Index für diesen Job kennt, denn
dort könnte inzwischen etwas anderes liegen.

**Archiv von Hand gelöscht:** Gibt es den Ordner des Jobs im Archiv nicht mehr, verschwinden seine Einträge am Ende des nächsten Laufs aus der Liste. Nur bei
einer eindeutigen Antwort und nur, wenn das Backup selbst noch da ist: Sonst ist es eher ein anderes Konto. `_already_kept` sieht aus demselben
Grund nach, ob die Kopie im Archiv noch da ist, bevor sie als Sicherung zählt.
