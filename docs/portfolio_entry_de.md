# Portfolio-Eintrag auf Deutsch

Deutsche Fassung von [upwork_portfolio_entry.md](upwork_portfolio_entry.md) für Profilseiten auf Projektplattformen. Die Ergebnisse stammen aus den Blindtests, die im README beschrieben sind. Wird neu gemessen, ändern sich beide Fassungen. Die Begriffe folgen dem [Glossar](glossary_de.md).

## Titel

Ask Your Database: Fragen in Alltagsenglisch werden zu SQL und Diagrammen

## Rolle

KI-Entwickler (persönliches Demoprojekt, vollständig selbst umgesetzt)

## Beschreibung (bis 600 Zeichen)

Eine Frage in Alltagsenglisch liefert die Antwort, ein Diagramm und das ausgeführte SQL. Kennzahlen sind zentral definiert: Das Modell wählt aus dem Katalog, der Code erzeugt das SQL. Für wiederkehrende Fragen läuft von Analysten geprüftes SQL. Schreibt das Modell SQL selbst, ist die Antwort zur Prüfung gekennzeichnet. Zugriffsregeln je Nutzer, Protokoll, reiner Lesezugriff. PostgreSQL und DuckDB. Blindtests mit Claude: 48/48 zurückgehaltene Fragen im Demo-Shop, 34/34 bei AdventureWorks mit 68 Tabellen. 514 automatisierte Tests. Persönliches Demoprojekt mit synthetischen Daten.

## Textblock

**Problem.** Fachabteilungen warten Stunden oder Tage, bis ein Analyst einfache Datenfragen beantwortet. Allgemeinen Chatbots kann man eine produktive Datenbank nicht anvertrauen: Sie schreiben selbstsicher SQL, das die falsche Zahl berechnet.

**Lösung.** Ich habe einen Agenten gebaut, der zuerst auf zentral definierte Kennzahlen zurückgreift. Kennzahlen, Dimensionen und Verknüpfungen sind einmal in einer semantischen Schicht festgelegt. Das Modell wählt aus diesem Katalog, und der Code erzeugt das SQL. „Umsatz“ bedeutet deshalb in jeder Antwort dasselbe. Für wiederkehrende Fragen mit komplizierter Logik, etwa nach der Wiederkaufsrate, wird SQL ausgeführt, das ein Analyst einmal geprüft hat, und die Antwort nennt den Prüfer. Alle übrigen Fragen beantwortet das Modell mit selbst geschriebenem SQL, und die Antwort ist zur Prüfung gekennzeichnet. Der Agent versteht Anschlussfragen („and for 2024?“) und relative Zeitangaben und stellt eine kurze Rückfrage, wenn eine Frage mehrdeutig ist. Jeder Nutzer sieht nur die Zeilen und Spalten, die seine Rolle erlaubt. Der Code schreibt die Regeln in jede Abfrage, deshalb lassen sie sich durch keine Formulierung einer Frage umgehen. Jede Frage steht in einem Protokoll, das Änderungen sichtbar macht. Fünf Schutzschichten sichern die Datenbank: eine SQL-Prüfung, die nur ein einzelnes SELECT auf bekannte Tabellen zulässt, eine Verbindung mit reinem Lesezugriff, kein Zugriff auf Dateien oder Netzwerk, Grenzen für Zeit und Speicher bei jeder Abfrage und die Bereinigung von Datenwerten, bevor das Modell sie sieht. Der Agent läuft mit ein und demselben semantischen Modell auf PostgreSQL und DuckDB. Tests belegen, dass jede Kennzahl auf beiden dieselben Zahlen liefert. Er ist nicht auf ein kleines Beispielschema beschränkt: Bei AdventureWorks von Microsoft mit 68 Tabellen ermittelt er, welche Tabellen eine Frage braucht, und zeigt dem Modell nur diese. Dieselben Funktionen stehen als MCP-Server für Claude Desktop und für KI-Agenten in Entwicklungsumgebungen (IDEs) bereit.

**Ergebnis.** In Blindtests mit Claude bearbeitete der Agent in der Datenbank des Demo-Shops 33 von 33 Entwicklungsfragen und 48 von 48 zurückgehaltenen Testfragen im ersten Versuch richtig, dazu 34 von 34 zurückgehaltenen Fragen zu AdventureWorks mit 68 Tabellen. Die Fragen verteilen sich auf acht Kategorien: freigegebene Abfrage, leicht, mittel, schwer, Ablehnung erwartet, Anschlussfrage, relative Zeitangabe und Rückfrage erwartet. Die meisten Routinefragen liefen über zentral definierte Kennzahlen, die schweren analytischen über gekennzeichnetes SQL. Methode, Rohantworten des Modells und ein Skript zum Reproduzieren der Ergebnisse liegen im Repository. Bei jedem Push laufen 514 automatisierte Tests. Sie enthalten auch Tausende automatisch erzeugte Angriffe auf die Sicherheitsprüfungen.

**Technik.** Python, PostgreSQL, DuckDB, sqlglot, semantische Schicht in YAML, Streamlit, MCP, APIs von Anthropic und OpenAI.

Dies ist ein persönliches Demoprojekt mit synthetischen Daten. Es werden keine Daten von Auftraggebern verwendet. Getestet wurde nur mit englischen Fragen.

Projektsprache ist Englisch. Schriftliche Unterlagen kann ich auch auf Deutsch liefern.

## Bildunterschriften

- `docs/images/demo-governed-answer.jpg` (Titelbild): Der Umsatz je Monat mit Diagramm. Die Kennzahl ist zentral definiert, das SQL hat der Code erzeugt.
- `docs/demo.de.mp4` (Untertitel auf Deutsch, Bedienoberfläche auf Englisch): Die laufende Anwendung, live aufgenommen. Nur die Wartezeiten auf das Modell sind gekürzt.
- `docs/images/demo-verified-query.jpg`: Eine freigegebene Abfrage. Die Antwort nennt den Prüfer und das Datum der Freigabe.
- `docs/images/demo-per-user-access.jpg`: Dieselbe Frage, aber nur die Daten, die diese Nutzerin sehen darf. Ihre Regeln stehen im ausgeführten SQL.
- `docs/images/demo-audit-log.jpg`: Das Protokoll: wer gefragt hat, was ausgeführt wurde und wie viele Zeilen zurückkamen.

Die Namen und Adressen der Nutzer in den Bildern, etwa `ana@shop.example`, sind erfunden.

Link: https://github.com/ethanzaidev-collab/ask-your-database
