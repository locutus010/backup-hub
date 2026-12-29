# Mehrere NAS-Ordner in einem Backup-Job

**Anlass:** Ein Backup-Job soll mehrere NAS-Ordner sichern, im Formular mit „+" ergänzt und mit einem Papierkorb-Symbol entfernt. Der Nutzer hat
den Entwurf am 2026-12-29 freigegeben. Gilt für Cloud und Festplatte, nicht für Sync und Fotos: Dort bleibt es bei einem Ordner.

**Erwogen:** je Ordner ein eigener interner Lauf (eigene Indexe und Versionslisten, mehrere Sperren) und das Umziehen bestehender Dateien in
Unterordner (tausende Verschiebungen in der Cloud). Gewählt: ein Lauf, dessen Pfade mit dem Unterordner beginnen.

## Ablage

- Jeder Ordner hat einen festen Namen, seinen Unterordner im Ziel. Er steht in der Config (`folder`, `more`) und ändert sich nie.
- Ein Job mit einem Ordner sichert wie bisher direkt in den Job-Ordner (Name leer). Kommen Ordner dazu, bleibt der erste dort.
- Neue Namen kommen vom Ordner auf dem NAS, bei Gleichheit mit „ (2)". Tabu sind auch Namen entfernter Ordner und alles, was im Job-Ordner
  schon auf oberster Ebene liegt. Entsteht später doch ein gleichnamiger Unterordner, wird er ausgelassen und als Fehler gemeldet.

## Entfernen und Wiederaufnehmen

- Entfernen löscht und archiviert nichts. Der Index vergisst die Dateien des Ordners, die Tabelle `left_folders` merkt sich Name und Pfad.
- Wird derselbe Pfad wieder aufgenommen, bekommt er seinen alten Namen. Weil der Index leer ist, vergleicht der Lauf mit dem, was wirklich
  in der Cloud liegt. So fällt auf, wenn der Nutzer dort inzwischen aufgeräumt hat.
- Einträge im Index, die zu keinem Ordner oder zu einem entfernten gehören, führen nie zu einer Löschung.
- Solange der Job läuft oder wartet, lassen sich seine Ordner nicht ändern.
- Wiederherstellen aus einem entfernten Ordner geht nur als Download.

## Schutz

- Fehlt ein Ordner, ist er nicht lesbar oder plötzlich leer, endet der ganze Lauf, bevor sich etwas ändert.
- Ordner eines Jobs dürfen nicht ineinander liegen.
- Ohne zusätzliche Ordner stehen die neuen Felder nicht in der Config, 0.7.0 kann sie dann weiter lesen.
