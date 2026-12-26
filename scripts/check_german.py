"""Check that the German texts carry the figures of the English ones and leave out no known limit.

    python scripts/check_german.py

tests/conftest.py runs it at the end of every test run, so CI does too, and fails the run if it finds something. It is
not a test itself, so that the number of tests the README reports stays the number of tests of the program.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORDS = {
    "en": "two three four five six seven eight nine ten eleven twelve",
    "de": "zwei drei vier fünf sechs sieben acht neun zehn elf zwölf",
}
MORE_WORDS = {"en": {"twenty": "20", "dozen": "12"}, "de": {"zwanzig": "20", "dutzend": "12"}}
MONTHS = {
    "en": "January February March April May June July August September October November December",
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
}

# The German README is shorter. The demo agrees line by line. The results may leave out a paragraph, but every line that
# is there has to be an English one, and the tables have to be whole. From the other sections it may leave things out.
SHORTENED = {
    "": "",
    "Was der Agent tut": ("What it does", "Safety: five layers", "Access control and audit"),
    "Starten": "Run it",
    "Lizenz": "License",
}
LIMITS = "Bekannte Grenzen"
# The English README names its limits where they belong, and its "Known limits" only sums them up. Each of these lines
# opens a list that the German one gives in full.
LISTS = {
    "Zugriffsregeln und Protokoll": "What this does not do:",
    "Messung mit AdventureWorks": "Read these with more care than the shop numbers:",
    "Messung mit dem Shop": "Read these numbers with care:",
    "ChatGPT-Abonnement statt API-Schlüssel": "What to know before relying on it:",
}
# The rest stand in running text. If one of these sentences changes, the German bullet has to be looked at again.
SENTENCES = [
    "The same person still wrote the code and both reviews, so the suggestion of an outside review stands.",
    "Its accuracy has only been measured on DuckDB, since the blind runs used the DuckDB prompt.",
    "The price is that the database can no longer push the query's own conditions into the filtered table, which costs speed on large tables.",
    'The app\'s "Signed in as" box is a demo switcher; a real deployment passes the user from its sign-in system.',
    "That mode is for trying the interface; it is not a model.",
    "Column values in the schema description are still sent; for those, use a model you host.",
    "Other warehouses need a small backend class like `PostgresDatabase` in `askdb/database.py`.",
]
GERMAN_ONLY = "Nur mit englischen Fragen getestet"

problems: list[str] = []


def expect(ok: bool, message: str) -> None:
    if not ok:
        problems.append(message)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def figures(text: str, language: str) -> list[str]:
    """Every figure in reading order, digits or words, in one notation. Link targets do not count."""
    named = {w: str(n) for n, w in enumerate(WORDS[language].split(), 2)} | MORE_WORDS[language]
    if language == "de":  # the questions quoted in the German text stay English
        named |= {w: str(n) for n, w in enumerate(WORDS["en"].split(), 2)}
    named |= {m.lower(): f"month {n}" for n, m in enumerate(MONTHS[language].split(), 1)}
    group, point = (",", ".") if language == "en" else (".", ",")
    out = []
    for token in re.findall(r"\d[\d.,]*\d|\d|[^\W\d_]+", re.sub(r"\]\([^)]*\)", "]", text)):
        if not token[0].isdigit():
            name = named.get(token.lower())
            if name and (token[0].isupper() or not name.startswith("month")):  # "May", not "may"
                out.append(name)
        elif re.fullmatch(rf"\d{{1,3}}(\{group}\d{{3}})+(\{point}\d+)?", token):
            out.append(token.replace(group, "").replace(point, "."))
        else:
            out.append(re.sub(r"(?<=\d),(?=\d)", ".", token) if language == "de" else token)
    return out


def split(text: str, level: str) -> dict[str, str]:
    parts = re.split(rf"^{level} (.+)$", text, flags=re.MULTILINE)
    return {"": parts[0], **dict(zip(parts[1::2], parts[2::2], strict=True))}


def with_figures(text: str, language: str) -> list[list[str]]:
    return [f for line in text.splitlines() if (f := figures(line, language))]


def bullets(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("- ")]


def list_after(text: str, opening: str) -> list[str]:
    """The bullets that follow this line, up to the first line that is neither a bullet nor empty."""
    lines = text.splitlines()
    if lines.count(opening) != 1:
        problems.append(f"README.md: the line {opening!r} is there {lines.count(opening)} times, not once")
        return []
    out = []
    for line in lines[lines.index(opening) + 1 :]:
        if line.startswith("- "):
            out.append(line)
        elif line:
            break
    return out


def paired(german: list[str], english: list[str], where: str) -> None:
    expect(len(german) == len(english) > 0, f"{where}: {len(german)} points in German, {len(english)} in English")
    for de, en in zip(german, english, strict=False):
        a, b = figures(de, "de"), figures(en, "en")
        expect(a == b, f"{where}: {a} in German, {b} in English\n    {de[:110]}")


def check_reading() -> None:
    english = "On 24 December 2026, 1,470 of 20,000 were right, 99.4% of them. Twenty years, a dozen; it may be [four](x9.md)."
    german = "Am 24. Dezember 2026 waren 1.470 von 20.000 richtig, 99,4 % davon. Zwanzig Jahre, ein Dutzend; vielleicht [vier](x8.md)."
    want = ["24", "month 12", "2026", "1470", "20000", "99.4", "20", "12", "4"]
    expect(figures(english, "en") == want == figures(german, "de"), "figures() does not read both languages alike")


def check_readme() -> None:
    de_text, en_text = read("README.de.md"), read("README.md")
    de, en = split(de_text, "##"), split(en_text, "##")
    known = {"Demo", "Ergebnisse", LIMITS, *SHORTENED}
    expect(set(de) == known, f"README.de.md: sections {sorted(set(de) ^ known)} are new or gone and would not be compared")

    expect(with_figures(de["Demo"], "de") == with_figures(en["Demo"], "en"), "Demo: the figures differ")

    english, position = with_figures(en["Results"], "en"), 0
    for line in de["Ergebnisse"].splitlines():
        if found := figures(line, "de"):
            if found in english[position:]:
                position = english.index(found, position) + 1
            else:
                problems.append(f"Ergebnisse: no English line has {found} at this place\n    {line[:110]}")
    rows = [
        [f for line in section.splitlines() if line.startswith("|") and (f := figures(line, language))]
        for section, language in ((de["Ergebnisse"], "de"), (en["Results"], "en"))
    ]
    expect(rows[0] == rows[1] and len(rows[0]) > 15, "Ergebnisse: the tables differ")

    for german, sources in SHORTENED.items():
        sources = (sources,) if isinstance(sources, str) else sources
        extra = set(figures(de[german], "de")) - set(figures("\n".join(en[s] for s in sources), "en"))
        expect(not extra, f"{german or 'opening'}: {sorted(extra)} is not in the English text")

    limits = split(de[LIMITS], "###")
    expected = {"", GERMAN_ONLY, "Weitere Grenzen", *LISTS}
    expect(set(limits) == expected, f"{LIMITS}: {sorted(set(limits) ^ expected)} is new or gone")
    expect(not figures(limits.get("", "") + limits.get(GERMAN_ONLY, ""), "de"), f"{LIMITS}: a figure without a source")
    for german, opening in LISTS.items():
        paired(bullets(limits.get(german, "")), list_after(en_text, opening), german)
    for sentence in SENTENCES:
        expect(sentence in en_text, f"README.md no longer says: {sentence}")
    paired(bullets(limits.get("Weitere Grenzen", "")), SENTENCES, "Weitere Grenzen")

    blocks = [re.search(r"```bash\n.*?```", s, re.DOTALL) for s in (de["Starten"], en["Run it"])]
    expect(all(blocks) and blocks[0][0] == blocks[1][0], "Starten: the commands differ")
    expect("](README.de.md)" in en[""] and "](README.md)" in de[""], "the two READMEs do not link to each other")
    demo = "persönliches Demoprojekt mit synthetischen Daten"
    expect(demo in de[""] and "synthetic" in en[""], "README.de.md does not open by saying that it is a demo")
    for name in re.findall(r"\]\((docs/[^)#]+)", de_text):
        expect((ROOT / name).exists(), f"README.de.md links to {name}, which is missing")


def check_portfolio_entry() -> None:
    de, en = read("docs/portfolio_entry_de.md"), read("docs/portfolio_entry.md")

    def paragraph(text: str, start: str) -> str:
        found = [line for line in text.splitlines() if line.startswith(start)]
        expect(len(found) == 1, f"portfolio entry: {len(found)} paragraphs start with {start!r}")
        return found[0] if found else ""

    short = "Eine Frage in Alltagsenglisch"
    pairs = {
        short: "Ask a business question in plain English",
        "**Problem.**": "**Problem.**",
        "**Lösung.**": "**Solution.**",
        "**Ergebnis.**": "**Result.**",
        "**Technik.**": "**Stack.**",
    }
    for german, english in pairs.items():
        paired([paragraph(de, german)], [paragraph(en, english)], f"portfolio entry, {german}")
    extra = set(figures(re.sub(r"`[^`]*`", "", de), "de")) - set(figures(en, "en"))
    expect(not extra, f"portfolio entry: {sorted(extra)} is not in the English text")
    expect(len(paragraph(de, short)) <= 600, "portfolio entry: the description is longer than 600 characters")
    expect("persönliches Demoprojekt mit synthetischen Daten" in de, "portfolio entry does not say that it is a demo")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    check_reading()
    check_readme()
    check_portfolio_entry()
    for problem in problems:
        print(f"FAIL  {problem}")
    print(f"{len(problems)} problems" if problems else "German and English texts agree")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
