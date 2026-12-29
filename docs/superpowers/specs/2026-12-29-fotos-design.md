# Fotos aus Proton Drive laden

**Anlass:** Die Proton-App am Handy sichert Fotos in die Foto-Zeitleiste von Proton. Sie sollen von dort aufs NAS, als dritte Art von Job
neben Backup und Sync. Der Nutzer hat den Entwurf am 2026-12-29 freigegeben, ausdrücklich nur in diese eine Richtung.

**Nicht dabei:** Hochladen, Löschen auf irgendeiner Seite, Alben, Fotos anderer Konten, Fotos aus Filen, eine Fotoansicht.

**Erwogen:** `takeout run` (lädt jedes Mal alles neu, ohne Prüfung einzelner Dateien) und `photo download /photos` (ganze Zeitleiste in einen
flachen Ordner, verliert gleichnamige Fotos). Gewählt: `photo timeline` lesen, Fehlendes in Gruppen nach Kennung laden, selbst prüfen und einsortieren.

## Verhalten

- **Nur lesen bei Proton:** `ProtonPhotos` kennt eine feste Liste erlaubter Befehle (`READING`). Jeder andere scheitert vor dem Start der CLI.
- **Ablage:** `JJJJ/JJJJ-MM/<name>` nach Aufnahmezeit in Ortszeit. Das Video eines Live-Photos liegt daneben,
  mit demselben Namensstamm, wenn beide auch bei Proton gleich heißen.
- **Auf dem NAS kommt nur dazu.** Nichts wird überschrieben oder gelöscht. Ist ein Name belegt, heißt das neue Foto „NAME (2)".
- **Erledigt** ist ein Foto, wenn seine Kennung mit derselben Prüfsumme in der Tabelle `photos` steht und die Datei dort mit richtiger Größe liegt.
  Fehlt sie oder ist sie anders groß, wird das Foto neu geladen. Aufräumen auf dem NAS hält also nicht.
- **Schon da:** Liegt am vorgesehenen Platz dieselbe Datei (Prüfsumme), wird sie übernommen statt geladen. Das hilft nach einem verlorenen Index
  oder wenn ein Foto bei Proton eine neue Kennung bekommt.
- **Laden:** in Gruppen in einen Arbeitsordner auf demselben Laufwerk, dann Prüfsumme, dann umbenennen. Gleichnamige nie in einem Aufruf.
  Was in der Gruppe nicht ankam oder nicht stimmt, wird einzeln versucht.
- **Preflight:** Mount da, Ordner beschreibbar, Anmeldung gültig, genug Platz. Wird der Ordner im Lauf ausgehängt oder ist er voll, endet der Lauf.
- **Eigene Warteschlange:** Der erste Lauf kann Stunden dauern und soll Backup und Sync nicht aufhalten.
- **Kein gemeinsamer Ordner mit einem Sync:** Der würde die Fotos wieder hochladen und Löschungen aufs NAS holen. Ein Backup des Ordners ist erlaubt.
