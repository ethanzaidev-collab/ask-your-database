# Glossar Englisch – Deutsch

Die deutschen Texte in diesem Repository (`README.de.md`, `docs/portfolio_entry_de.md`, die Untertitel in `docs/demo.de.mp4`) verwenden die Begriffe aus dieser Tabelle. Quellen geprüft am 26. Dezember 2026.

## Betriebswirtschaft

| Englisch | Deutsch | Hinweis | Quelle |
|---|---|---|---|
| metric | Kennzahl | | [Destatis][destatis] |
| revenue | Umsatz | Nicht „Umsatzerlöse“: Das ist ein Posten der Gewinn- und Verlustrechnung mit eigener gesetzlicher Definition. Hier zählen abgeschlossene Bestellungen nach Abzug von Rabatten | [§ 277 Abs. 1 HGB][hgb277] |
| gross profit margin | Rohertragsquote | Anteil des Rohertrags am Umsatz | [Destatis][destatis], [Gabler][rohertrag] |
| repeat customer rate | Wiederkaufsrate | Anteil der Käufer, die mehr als einmal kaufen | [Gabler][wiederkauf] |
| lapsed customer | inaktiver Kunde | | Projekt |
| order, order line | Bestellung, Bestellposition | | Projekt |
| sales channel | Vertriebskanal | | Projekt |

## Daten und Technik

| Englisch | Deutsch | Hinweis | Quelle |
|---|---|---|---|
| semantic model, semantic layer | semantisches Modell, semantische Schicht | | [Microsoft][rls] |
| governed metric | zentral definierte Kennzahl | | Projekt |
| catalog | Kennzahlenkatalog, kurz: Katalog | | Projekt |
| verified query | freigegebene Abfrage | Einmal fachlich geprüft und mit Namen freigegeben. In der Anwendung: „Verified“ | Projekt |
| model-written SQL, labelled for review | vom Modell geschriebenes SQL, zur Prüfung gekennzeichnet | | Projekt |
| row-level security | Sicherheit auf Zeilenebene (Row-Level Security) | Meint die Funktion der Datenbank | [Microsoft][rls] |
| access policy, access rules | Richtliniendatei, Zugriffsregeln | | Projekt |
| audit log | Protokoll | | [BSI][bsi] |
| hash-chained, tamper-evident | mit Hashwerten verkettet, macht Änderungen sichtbar | Nicht „manipulationssicher“: Änderungen werden erkannt, nicht verhindert | Projekt |
| personal data | personenbezogene Daten | | [Art. 4 Nr. 1 DSGVO][dsgvo] |
| retention rule | Regel für Aufbewahrung und Löschung | | Projekt |
| follow-up question | Anschlussfrage | | Projekt |
| clarifying question | Rückfrage | | Projekt |
| to decline | ablehnen | Die Frage wird nicht beantwortet, der Grund wird genannt | Projekt |
| tier | Kategorie | | Projekt |
| near miss | Beinahe-Treffer | Ähnelt einer freigegebenen Abfrage, fragt aber etwas anderes | Projekt |
| table lookup | Tabellensuche | | Projekt |
| reference query | Referenzabfrage | | Projekt |
| held-out | zurückgehalten | | Projekt |
| blind run | Blindtest | | Projekt |
| side channel | Seitenkanal | | Projekt |
| personal demo project | persönliches Demoprojekt | Nicht „Referenzprojekt“ | Projekt |

„Projekt“ heißt: für diese Texte festgelegt, ohne externe Quelle.

**Nicht verwendet:** „DSGVO-konform“, „revisionssicher“, „manipulationssicher“, „rechtssicher“. Nichts davon wurde geprüft.

[destatis]: https://www.destatis.de/DE/Themen/Querschnitt/Jahrbuch/jb-binnenhandel.pdf?__blob=publicationFile
[hgb277]: https://www.gesetze-im-internet.de/hgb/__277.html
[rohertrag]: https://wirtschaftslexikon.gabler.de/definition/rohertrag-43550
[wiederkauf]: https://wirtschaftslexikon.gabler.de/definition/haushaltspanel-35411
[rls]: https://learn.microsoft.com/de-de/fabric/security/service-admin-row-level-security
[bsi]: https://www.bsi.bund.de/SharedDocs/Downloads/DE/BSI/Mindeststandards/Mindeststandard_BSI_Protokollierung_und_Detektion_Version_2_0.pdf?__blob=publicationFile&v=3
[dsgvo]: https://eur-lex.europa.eu/legal-content/DE/TXT/PDF/?uri=CELEX%3A32016R0679
