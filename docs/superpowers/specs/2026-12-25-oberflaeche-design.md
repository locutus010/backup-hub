# Oberfläche: Überblick statt Kartenstapel

**Anlass:** Die Oberfläche soll moderner und professioneller wirken. Bisher bekam jeder Job eine gleich große Karte, von sechs Jobs waren drei
zu sehen, und ob jede Nacht ein Backup lief, stand nirgends. Der Nutzer hat den klickbaren Entwurf am 2026-12-25 freigegeben.

**Ziel:** Ein Blick beantwortet „Ist alles gesichert?" und „Was braucht mich?". Kein neues Bausystem, keine fremden Bibliotheken, keine neue Schrift.

**Erwogen:** nur Farben und Abstände auffrischen (löst den fehlenden Überblick nicht), Kacheln mit Kennzahlen (viel Fläche, wenig Auskunft),
Seitenleiste mit kompakter Jobliste (gewählt).

- **Rahmen:** Seitenleiste mit Bereichen und Stand der Verbindungen. Auf dem Telefon Navigation unten, Verbindungen oben rechts.
- **Jobliste:** je Job eine Zeile mit Name und Strecke, den letzten 14 Tagen, letztem und nächstem Lauf. Sichtbar ist nur „Starten" oder „Anhalten",
  alles Weitere im Menü. Was auf den Nutzer wartet, nennt die Überschrift, und die Meldung steht unter dem Job.
- **Reihenfolge (2026-12-30):** Der Nutzer ordnet die Jobs selbst, am Griff oder im Menü. Deshalb rücken Jobs mit Problemen nicht mehr nach oben,
  die Liste springt nie von allein. Gespeichert als `order` unter `[general]`, erst nach dem ersten Umordnen. Sie gilt auch für gleichzeitig fällige Jobs.
- **Die letzten 14 Tage** kommen vom Server (`days` je Job in `/api/status`). Ein Tag gilt so, wie sein letzter Lauf endete. Lief davor etwas
  schief, ist er höchstens „mit Hinweisen". Höhe und Farbe sagen dasselbe, dazu ein Satz für Vorleseprogramme.
- **Läufe** stehen nach Tagen gruppiert, mit Uhrzeit, Symbol und Dauer.
- **Farbe** hat immer Bedeutung: Petrol für Backup und die Hauptaktion, Violett für Sync, Gelb für Hinweise, Rot für Gescheitertes.
- **Nicht dabei:** neuer Aufbau für „Dateien" und „Einstellungen", sie übernehmen nur den Stil.
