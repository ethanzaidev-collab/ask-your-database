# Untertitel im Demo-Video

1. **Ask Your Database**: Antworten aus einer Datenbank, die nur gelesen wird
2. Fragen Sie in normalem Englisch. Das Modell wählt eine Kennzahl aus einem **zentral definierten Katalog**, der Code erzeugt das SQL.
3. Sie erhalten ein Diagramm, die Zahlen, eine Zusammenfassung in einem Satz und **genau das ausgeführte SQL**.
4. **Anschlussfragen** behalten den Zusammenhang, wie im Gespräch mit einem Analysten.
5. Für wiederkehrende Fragen läuft **SQL, das ein Analyst geprüft hat**. Die Antwort nennt den Prüfer.
6. Außerhalb des Katalogs schreibt das Modell das SQL selbst. Die Antwort ist dann **zur Prüfung gekennzeichnet**.
7. Diese Datenbank enthält keine Kostendaten: Der Agent **sagt das, statt zu raten**.
8. Der Agent kann nichts ändern: **nur SELECT**, im Code geprüft, über eine Verbindung mit reinem Lesezugriff.
9. **Zugriff je Nutzer**: Maria ist für Deutschland und Frankreich zuständig. Dieselbe Frage, nur ihre Zeilen.
10. Ihre Regeln schreibt **der Code in jede Abfrage, unterhalb des Modells**. Kein Prompt kommt daran vorbei.
11. Jede Frage wird **protokolliert**: wer, was, wie viele Zeilen. Die Einträge sind verkettet, Änderungen fallen auf.

# Schlusstafel im Demo-Video

Ask Your Database

Jede Antwort sagt, woher sie kommt.

Freigegeben: SQL, das ein Analyst geprüft hat, unverändert ausgeführt

Zentral definiert: vom Code aus den offiziellen Definitionen der Kennzahlen erzeugt

SQL vom Modell: im Code kontrolliert, nur lesend, zur Prüfung gekennzeichnet

Zugriffsregeln je Nutzer und ein Protokoll, das Änderungen sichtbar macht, bei jeder Frage

github.com/ethanzaidev-collab/ask-your-database

PostgreSQL und DuckDB, MCP-Server, automatisierte Tests.

Live aufgenommen mit GPT-6.2 Sol und synthetischen Daten. Wartezeiten sind gekürzt, die deutschen Texte wurden nachträglich eingefügt.
