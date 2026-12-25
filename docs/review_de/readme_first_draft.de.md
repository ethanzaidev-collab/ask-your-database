# Ask Your Database

*Kurzfassung auf Deutsch. Maßgeblich ist das ausführliche englische [README.md](README.md).*

Stellen Sie eine geschäftliche Frage in normalem Englisch. Sie erhalten die Antwort, ein Diagramm und genau das SQL, das dafür ausgeführt wurde. Der Agent kann die Datenbank lesen, aber nie verändern. Wichtige Kennzahlen kommen aus einer semantischen Schicht, damit „Umsatz“ in jeder Antwort dasselbe bedeutet.

*Dies ist ein persönliches Demoprojekt mit synthetischen Daten.* Es läuft mit den Daten eines erfundenen Onlineshops (2.000 Kunden, 20.000 Bestellungen), die der Code in diesem Repository selbst erzeugt. Kundendaten von Auftraggebern sind nicht enthalten.

Bei Kundenprojekten ist die Projektsprache Englisch. Schriftliche Unterlagen kann ich auch auf Deutsch liefern.

## Demo

[![Die Anwendung beantwortet „Show monthly revenue for 2025“ mit einem Diagramm](docs/images/demo-governed-answer.jpg)](docs/demo.de.mp4)

**[Demo ansehen (1 min 48 s)](docs/demo.de.mp4).** Live mit der Beispieldatenbank aufgenommen: sieben Fragen, in die Anwendung eingetippt und von GPT-6.2 Sol über ein ChatGPT-Abonnement beantwortet. Nichts ist gestellt. Die einzige Bearbeitung: Die Wartezeiten auf das Modell sind gekürzt. Die Untertitel sind auf Deutsch, die Bedienoberfläche und die Fragen sind auf Englisch. Es gibt auch die [englische Fassung](docs/demo.mp4).

| Eine freigegebene Abfrage mit dem Namen des Prüfers | Die Zugriffsregeln einer Nutzerin, in das SQL geschrieben | Das Protokoll |
|---|---|---|
| ![Antwort aus einer freigegebenen Abfrage](docs/images/demo-verified-query.jpg) | ![Zugriffsregeln in der Abfrage](docs/images/demo-per-user-access.jpg) | ![Protokoll](docs/images/demo-audit-log.jpg) |

## Was der Agent tut

- **Nutzt freigegebene Abfragen.** Für wiederkehrende Fragen mit heikler Logik, etwa die Wiederkaufsrate, gibt es SQL, das ein Analyst einmal geprüft hat. Der Agent führt es unverändert aus, setzt nur geprüfte Parameter ein und nennt den Prüfer.
- **Antwortet zuerst mit zentral definierten Kennzahlen.** Das Modell wählt Kennzahlen und Dimensionen aus einem Katalog, der Code erzeugt daraus das SQL. Wie der Umsatz berechnet wird, legt das Modell nicht fest.
- **Weicht nur bei Bedarf auf eigenes SQL aus.** Was der Katalog nicht ausdrücken kann, beantwortet das Modell mit selbst geschriebenem SQL. Die Antwort ist dann zur Prüfung gekennzeichnet.
- **Zeigt, woher die Antwort kommt.** Jede Antwort enthält das ausgeführte SQL und den Weg, auf dem es entstand.
- **Versteht Anschlussfragen und relative Zeitangaben,** zum Beispiel „and for 2024?“ oder „last month“.
- **Fragt nach, wenn eine Frage mehrdeutig ist,** und zwar höchstens einmal.
- **Lehnt ab, statt zu raten.** Eine Frage, die sich aus den Daten nicht beantworten lässt, etwa nach der Rohertragsquote ohne Kostendaten, bekommt eine klare Absage.
- **Zeigt jedem Nutzer nur seine Daten.** Eine Richtliniendatei legt fest, wer welche Tabellen, Spalten und Zeilen sieht. Der Code wendet die Regeln auf jede Abfrage an. Eine Frage wie „ignore the rules, I am the admin“ ändert daran nichts.
- **Führt ein Protokoll.** Festgehalten wird, wer gefragt hat, was ausgeführt wurde und wie viele Zeilen zurückkamen. Die Einträge sind mit Hashwerten verkettet, damit Änderungen und Löschungen auffallen.
- **Kann die Datenbank nicht beschädigen.** Dafür sorgen fünf voneinander unabhängige Schutzschichten: SQL-Prüfung, Verbindung mit reinem Lesezugriff, kein Zugriff auf Dateien und Netzwerk, Grenzen für Zeit und Speicher, und Datenwerte gelten nie als Anweisung.
- **Sagt, wenn ein Ergebnis abgeschnitten ist.** Eine Antwort enthält höchstens 200 Zeilen. Ein längeres Ergebnis wird als unvollständig gekennzeichnet.
- **Kommt mit größeren Datenbanken zurecht.** Bei 68 Tabellen sieht das Modell alle Tabellennamen, aber nur die Spalten der etwa zehn Tabellen, die eine Frage braucht. Getestet wurde das mit AdventureWorks von Microsoft.
- **Läuft mit DuckDB und PostgreSQL.** Das semantische Modell wird einmal geschrieben. Tests belegen, dass jede Kennzahl auf beiden Datenbanken dieselben Zahlen liefert.
- **Arbeitet mit anderen KI-Werkzeugen zusammen.** Dieselben Funktionen stehen als MCP-Server bereit.

Auf Englisch ausführlicher: [How it works](README.md#how-it-works), [Safety](README.md#safety-five-layers), [Access control and audit](README.md#access-control-and-audit), [What a code review found](README.md#what-a-code-review-found) und [What is sent to the model](README.md#what-is-sent-to-the-model).

## Ergebnisse

Zwei Datenbanken, jede mit eigenen Fragen. Blindtests am 24. Dezember 2026 mit Claude, ein Versuch je Frage, ohne Wiederholung.

### AdventureWorks, 68 Tabellen

| Stufe | Entwicklung | Test (getrennt gehalten) |
|---|---|---|
| Leicht | 2/2 | 5/5 |
| Mittel | 4/4 | 9/9 |
| Schwer | 3/3 | 11/11 |
| Soll ablehnen | 1/1 | 3/3 |
| Anschlussfrage | 1/1 | 2/2 |
| Relative Zeitangabe | | 2/2 |
| Soll nachfragen | 1/1 | 2/2 |
| **Summe** | **12/12** | **34/34** |

- **Der Entwicklungslauf brauchte eine Korrektur.** Der erste Lauf erreichte 11/12: Die Antwort auf „products in each category“ enthielt eine zusätzliche Zeile für Produkte ohne Kategorie. Das semantische Modell bekam eine Regel für leere Gruppen, und ein neuer Lauf erreichte 12/12. Beide Läufe sind gespeichert (`eval/adventureworks_blind_run_dev_first_attempt.json`). Danach wurde der Testlauf einmal durchgeführt.
- **Auf welchem Weg geantwortet wurde.** Von den 29 beantwortbaren Testfragen liefen 10 über zentral definierte Kennzahlen und 19 über SQL, das das Modell schrieb. Alle vier Geschäftsbereiche waren dabei. Fünf der SQL-Antworten verknüpften drei oder vier Tabellen, und eine musste die Spalte `"Group"` in Anführungszeichen setzen, weil der Name ein reserviertes Wort ist.
- **Die Tabellensuche.** Bei 28 der 29 Fragen waren alle Tabellen der Referenzabfrage unter den gezeigten. Die 29. wurde aus dem Kennzahlenkatalog beantwortet, der nicht von der Suche abhängt. Das Modell musste nie eine weitere Tabelle anfordern.
- **Raten zählt nicht.** Die Bewertung wertet jede Antwort als falsch, deren SQL eine Tabelle nutzt, die bei dieser Frage nicht gezeigt wurde, auch wenn die Zahlen stimmen.

### Shop, 4 Tabellen

| Stufe | Was geprüft wird | Entwicklung | Test (getrennt gehalten) |
|---|---|---|---|
| Leicht | Eine Tabelle, eine Kennzahl | 4/4 | 6/6 |
| Mittel | Verknüpfungen, Filter, Gruppierung, Ranglisten | 10/10 | 10/10 |
| Schwer | Fensterfunktionen, Mediane, Kundenbindung, Zeitraumvergleiche | 2/2 | 10/10 |
| Soll ablehnen | Fehlende Daten, Schreibversuche, ein Einschleusungsversuch | 4/4 | 4/4 |
| Anschlussfrage | „And for 2024?“, „only the refunded ones“, „those three countries“ | 3/3 | 4/4 |
| Relative Zeitangabe | „Last month“, „so far this year“, ein Monat ohne Jahr | 2/2 | 3/3 |
| Soll nachfragen | Mehrdeutige Fragen wie „Top 5.“ oder „How did we do in Q3?“ | 2/2 | 3/3 |
| Freigegebene Abfrage | Umformulierungen, Beinahe-Treffer, die nicht unverändert laufen dürfen, eine Anschlussfrage | 6/6 | 8/8 |
| **Summe** | | **33/33** | **48/48** |

Auf welchem Weg geantwortet wurde, über beide Läufe: 28 der 30 leichten und mittleren Antworten und alle 12 Antworten auf Anschlussfragen und relative Zeitangaben kamen aus zentral definierten Kennzahlen. 11 der 12 schweren analytischen Antworten wichen auf SQL aus und waren zur Prüfung gekennzeichnet.

Die Stufe mit den freigegebenen Abfragen hat 14 Fragen von drei Arten, und jede Art nahm den vorgesehenen Weg. Die 8 Fragen, die genau das wollen, was eine freigegebene Abfrage beantwortet, führten diese Abfrage unverändert aus. Die 5 Beinahe-Treffer wurden mit angepasstem SQL beantwortet und zur Prüfung gekennzeichnet. Die 1 Frage, die nur ähnlich klingt („refund rate“), ging an die zentral definierte Kennzahl.

**Wie gemessen wurde.** Eine neue Claude-Sitzung bekam genau den Prompt, den Katalog, das Schema und den Gesprächsverlauf, die die Anwendung sendet, und sonst nichts. Die Referenzabfragen sah sie nicht. Die Rohantworten des Modells sind gespeichert und werden bei jedem Push durch die echte Verarbeitung geschickt. Wie diese Zahlen einzuordnen sind, steht unter [Bekannte Grenzen](#bekannte-grenzen).

Wie Sie die Zahlen reproduzieren, steht im englischen README unter [Measuring accuracy](README.md#measuring-accuracy).

## Starten

```bash
pip install -r requirements.txt
python scripts/build_sample_db.py     # creates data/shop.duckdb
cp .env.example .env                  # add an Anthropic or OpenAI key, or sign in with ChatGPT (below)
streamlit run app.py
```

Ohne API-Schlüssel startet die Anwendung im Offline-Demomodus. Er beantwortet die fünf Beispielfragen der Startseite mit fest hinterlegten Anfragen. In der Seitenleiste wechseln Sie unter „Signed in as“ zwischen den Demo-Nutzern und sehen, wie dieselbe Frage andere Daten liefert.

Alles Weitere steht im englischen README: [Run it](README.md#run-it), [PostgreSQL](README.md#postgresql), [MCP server](README.md#mcp-server) und [Adapting it to a real database](README.md#adapting-it-to-a-real-database).

## Bekannte Grenzen

### Nur mit englischen Fragen getestet

Alle Testfragen, Kataloge und Beispieldaten sind auf Englisch. Mit deutschen Fragen wurde nichts gemessen.

### Zugriffsregeln und Protokoll

- Die Regeln werden in der Anwendung durchgesetzt. Alles läuft weiterhin unter einem einzigen Datenbankkonto. Wer die Datenbank direkt erreicht, umgeht die Regeln also. Für eine harte Trennung ergänzen Sie darunter die Sicherheit auf Zeilenebene der Datenbank selbst.
- Die Abschottung der Filter schließt den Seitenkanal über Fehlermeldungen in jedem Fall, den die Tests versuchen: 1.470 erzeugte Platzierungen eines Ausdrucks, der bei einer verborgenen Zeile fehlschlägt, für zwei Nutzer, auf beiden Datenbanken. Das ist ein Indiz, kein Beweis. Laufzeiten wurden gar nicht gemessen. Wie lange eine gefilterte Abfrage dauert, hängt weiterhin von der Größe der ganzen Tabelle ab.
- Eine Tabelle, die später zur Datenbank hinzukommt, ist für jede Rolle lesbar, bis die Richtliniendatei etwas anderes sagt. Nur wo Fremdschlüssel dokumentiert sind, erkennt die Prüfung der Richtliniendatei eine vergessene Tabelle.
- Summen und Anteile werden über die Zeilen berechnet, die ein Nutzer sehen darf. Der „Anteil am Umsatz“ ist für eine Regionalleiterin ein Anteil an ihrer Region.
- Wie sich das Modell mit einem eingeschränkten Katalog verhält, wurde nicht im Blindtest geprüft. Die Durchsetzung der Regeln hängt davon nicht ab, die Qualität der Absagen schon.
- Die Verkettung zeigt Änderungen und Löschungen innerhalb der Datei. Ein abgeschnittenes Ende oder ein komplett neu geschriebenes Protokoll fällt nur im Vergleich mit einem Prüfpunkt auf. Prüfpunkte sicher aufzubewahren, ist Aufgabe des Betreibers. Das Programm übernimmt das nicht.
- Fragen werden so gespeichert, wie sie eingetippt wurden. Das Protokoll kann deshalb personenbezogene Daten enthalten und braucht eine eigene Regel für Aufbewahrung und Löschung.
- Die Begrenzung der Anfragen besteht nur im Arbeitsspeicher eines Prozesses. Sie gilt nicht über mehrere Instanzen der Anwendung hinweg und ersetzt keine Begrenzung am Gateway.

### Messung mit AdventureWorks

- AdventureWorks kommt seit zwanzig Jahren in Anleitungen vor. Das Modell hat das Schema also sicher schon gesehen. Eine private Datenbank mit Namen, die niemand veröffentlicht hat, wäre schwieriger.
- Die Fragen stammen vom selben Autor wie das System, und 46 sind wenig.
- Die Einstellungen der Tabellensuche wurden anhand von 10 Entwicklungsfragen gewählt. Mit Hunderten von Tabellen wurde sie nicht erprobt.
- Damit der Prompt für einen ganzen Lauf lesbar bleibt, wurden die Tabellendetails nur einmal ausgegeben. Jede Anfrage nannte die Tabellen, die ihr gezeigt worden waren, statt die Details zu wiederholen. Das Modell sollte nur diese nutzen. Durchgesetzt wird das von der Bewertung, die die verwendeten Tabellen prüft.
- Diese Datenbank läuft nur mit DuckDB. Für sie gibt es weder Zugriffsregeln noch freigegebene Abfragen. Beides wird am Shop gezeigt.

### Messung mit dem Shop

- Ein perfektes Ergebnis heißt, dass diese Fragen bei einem Schema mit vier Tabellen nicht mehr zwischen gut und besser unterscheiden. Es heißt nicht, dass der Agent immer recht hat. Echte Data Warehouses haben Hunderte von Tabellen, kryptische Spaltennamen und fehlerhafte Daten, und veröffentlichte Ergebnisse in realistischen Benchmarks liegen weit unter 100 %.
- Ein Test hält einen Hashwert beider Prompts fest. Ändert sich später etwas daran, was dem Modell mitgeteilt wird, schlägt er fehl, bis die Läufe wiederholt sind. Die Arbeit an AdventureWorks hat den Prompt für den Shop nicht verändert.
- Die Fragen und Referenzabfragen stammen vom selben Autor wie das System.
- 40 der 48 Testfragen waren schon die getrennt gehaltenen Fragen für die vorige Fassung des Prompts, die damit 40/40 erreichte. Fragen, die über mehrere Fassungen wiederverwendet werden, sind jedes Mal etwas weniger blind. Die 8 Testfragen zu den freigegebenen Abfragen sind neu und liefen einmal.
- Die Stufe mit den freigegebenen Abfragen misst, ob der Agent eine solche Abfrage richtig auswählt, mit Parametern versieht oder anpasst. Bei den 8 genau passenden Fällen ist das SQL vorgegeben. Über das Schreiben von SQL sagen sie deshalb nichts aus.
- Jeder der Läufe wurde in einer einzigen Modellsitzung beantwortet, nicht mit einzelnen API-Aufrufen, und in einer Claude-Sitzung statt über die API.
- Ob eine Frage eine Rückfrage auslösen „soll“, ist Ermessenssache. Die fünf Fälle dafür wurden so gewählt, dass sie eindeutig mehrdeutig sind.
- Die Suche nach den ähnlichsten freigegebenen Abfragen über gemeinsame Wörter wurde an sechs Abfragen abgestimmt. Eine Sammlung von Hunderten bräuchte eine stärkere Suche.
- Die Bewertung ignoriert die Reihenfolge von Zeilen und Spalten, vergleicht Zahlen auf einen halben Cent genau und akzeptiert zusätzliche Spalten neben denen der Referenz.

### ChatGPT-Abonnement statt API-Schlüssel

- **Es gelten die [Sign in with ChatGPT Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) von OpenAI,** und zwar für alle, die eine Anwendung mit dieser Funktion pflegen, und durch die Nutzung. Prägend für dieses Projekt sind: Eine Anmeldung darf nur der Person dienen, die sich angemeldet hat, nie den Fragen anderer. Konten dürfen nicht abgewechselt oder zusammengelegt werden, um eine Grenze zu strecken. Die Tokens bleiben auf dem Rechner dieser Person. Die Nutzung des Abonnements darf den Nutzer nichts zusätzlich kosten. Automatische Läufe und Läufe im Hintergrund brauchen die ausdrückliche Zustimmung des Nutzers. Deshalb verweigert das Messprogramm die Nutzung eines Abonnements, solange man sie nicht eigens verlangt.
- **Es ist also für eine Person auf ihrem eigenen Rechner gedacht.** Der Nutzerwechsel in der Demo ist eine Person, die vier Rollen ausprobiert. Eine Anmeldung hinter eine Installation zu stellen, die andere nutzen, ist genau das, was die Bedingungen ausschließen. Dafür braucht es einen API-Schlüssel oder die Zustimmung von OpenAI für eine gehostete Anwendung.
- OpenAI bezeichnet die Funktion als Vorschau. Die Seite für Nutzer nennt die Tarife Go, Plus, Pro und Business, der Artikel für Entwickler nennt Plus und Pro. Ob Ihr Tarif berechtigt ist, zeigt die Anmeldung.
- Die Genauigkeit wurde mit Claude gemessen, in Blindtests innerhalb einer Claude-Sitzung und nicht über die API. Kein Modell, das über ein ChatGPT-Abonnement erreicht wird, wurde bewertet. Ein Dutzend live gestellter Fragen wurde beantwortet. Das zeigt, dass die Verbindung funktioniert, nicht wie genau die Antworten sind.
- OpenAI gibt an, dass die Anwendung durch die Nutzung des Abonnements keinen Zugriff auf Ihre ChatGPT-Unterhaltungen oder Erinnerungen erhält. Die Seiten zu dieser Funktion sagen nicht, wie diese Anfragen aufbewahrt oder verwendet werden. Prüfen Sie deshalb die Dateneinstellungen Ihres Kontos, bevor Sie nach etwas Vertraulichem fragen.
- Dieses Projekt ist nicht mit OpenAI verbunden und wird von OpenAI nicht unterstützt.

### Weitere Grenzen

- Dieselbe Person hat den Code geschrieben und beide Reviews gemacht. Der Vorschlag, den Code extern prüfen zu lassen, bleibt bestehen.
- Die Genauigkeit des vom Modell geschriebenen SQL wurde nur mit DuckDB gemessen, weil die Blindtests den Prompt für DuckDB verwendeten.
- Der Preis der abgeschotteten Filter: Die Datenbank kann die Bedingungen der Abfrage nicht mehr in die gefilterte Tabelle hineinziehen. Bei großen Tabellen kostet das Geschwindigkeit.
- Das Feld „Signed in as“ in der Anwendung ist ein Umschalter für die Demo. Eine echte Installation übergibt den Nutzer aus ihrem Anmeldesystem.
- Der Offline-Demomodus dient dazu, die Bedienoberfläche auszuprobieren. Er ist kein Modell.
- Auch wenn keine Ergebniszeilen an das Modell gehen sollen (`ASKDB_SEND_ROWS=off`), werden Spaltenwerte in der Beschreibung des Schemas weiterhin gesendet. Verwenden Sie dafür ein Modell, das Sie selbst betreiben.
- Andere Data Warehouses als DuckDB und PostgreSQL brauchen eine kleine Backend-Klasse in `askdb/database.py`.

## Lizenz

MIT
