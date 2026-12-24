"""Build data/adventureworks.duckdb from Microsoft's AdventureWorks OLTP install script.

    python scripts/build_adventureworks.py

AdventureWorks is Microsoft's long-standing sample company database: 68 tables in five
business areas (Sales, Production, Purchasing, Person, HumanResources). The script and its
CSV files are published under the MIT license in github.com/microsoft/sql-server-samples.

This script downloads that one zip file (17.5 MB, checked against a pinned SHA-256), reads
the table definitions, keys and column descriptions out of Microsoft's own instawdb.sql,
and loads the CSV files into DuckDB. No third-party conversion code is used or run.
It also writes semantic/adventureworks.schema.json: tables, columns, keys and Microsoft's
descriptions, which the agent uses to find the right tables for a question.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
URL = (
    "https://github.com/microsoft/sql-server-samples/releases/download/adventureworks/"
    "AdventureWorks-oltp-install-script.zip"
)
SHA256 = "58962e94ea386ef7cd3d8a08211bfd42a79d9b81bdd68fd4b6b0051de6c5bd42"
ZIP_PATH = ROOT / "data" / "adventureworks" / "AdventureWorks-oltp-install-script.zip"
DB_PATH = ROOT / "data" / "adventureworks.duckdb"
SCHEMA_PATH = ROOT / "semantic" / "adventureworks.schema.json"

# SQL Server type -> DuckDB type. Binary and spatial columns are left out (see SKIPPED); tree positions are kept as text.
TYPES = {
    "int": "INTEGER", "smallint": "SMALLINT", "tinyint": "SMALLINT", "bigint": "BIGINT",
    "bit": "BOOLEAN", "flag": "BOOLEAN", "namestyle": "BOOLEAN",
    "money": "DECIMAL(19,4)", "smallmoney": "DECIMAL(10,4)", "float": "DOUBLE",
    "datetime": "TIMESTAMP", "date": "DATE", "time": "TIME",
    "nvarchar": "VARCHAR", "nchar": "VARCHAR", "varchar": "VARCHAR", "char": "VARCHAR",
    "name": "VARCHAR", "phone": "VARCHAR", "accountnumber": "VARCHAR", "ordernumber": "VARCHAR",
    "uniqueidentifier": "VARCHAR", "xml": "VARCHAR", "hierarchyid": "VARCHAR",
}
SKIPPED = {"varbinary", "geography"}
# Computed columns have no declared type in the script; the CSV files carry their values.
COMPUTED_TYPES = {
    "LineTotal": "DECIMAL(38,6)", "TotalDue": "DECIMAL(19,4)", "StockedQty": "DECIMAL(9,2)",
    "OrganizationLevel": "SMALLINT", "DocumentLevel": "SMALLINT",
    "SalesOrderNumber": "VARCHAR", "AccountNumber": "VARCHAR",
}


def download(path: Path = ZIP_PATH) -> Path:
    """Fetch the zip once and check it is byte-for-byte the file this script was written against."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {URL}")
        partial = path.with_suffix(".part")
        with urllib.request.urlopen(URL, timeout=120) as response, open(partial, "wb") as out:  # noqa: S310 - fixed https URL
            while chunk := response.read(1 << 20):
                out.write(chunk)
        partial.replace(path)  # only a complete download gets the final name
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != SHA256:
        raise SystemExit(f"{path} has SHA-256 {digest}, expected {SHA256}. Delete it and run again.")
    return path


def _names(text: str) -> list[str]:
    """Bracketed names in a column list. The script comments one key column out, so comments go first."""
    return re.findall(r"\[(\w+)\]", re.sub(r"--[^\n]*", "", text))


def parse_script(text: str) -> dict:
    """Tables, columns, load settings, keys and descriptions from instawdb.sql."""
    tables: dict[str, dict] = {}
    for area, name, body in re.findall(r"CREATE TABLE \[(\w+)\]\.\[(\w+)\]\((.*?)\)\s*ON \[PRIMARY\]", text, re.S):
        columns = []
        for line in body.splitlines():
            found = re.match(r"\s*\[(\w+)\]\s+(AS\s|\[?(\w+)\]?(\([\d, ]+\))?)", line)
            if not found:
                continue  # a CONSTRAINT line
            column, computed = found.group(1), found.group(2).startswith("AS")
            source = "computed" if computed else found.group(3).lower()
            if computed:
                kind = COMPUTED_TYPES.get(column, "VARCHAR")
            elif source in ("decimal", "numeric"):
                kind = f"DECIMAL{(found.group(4) or '(18,0)').replace(' ', '')}"
            else:
                kind = TYPES.get(source)
            columns.append({"name": column, "type": kind, "source_type": source, "computed": computed})
        tables[name] = {"area": area, "columns": columns, "primary_key": [], "foreign_keys": [], "description": ""}

    for name, file, options in re.findall(
        r"BULK INSERT \[\w+\]\.\[(\w+)\] FROM '\$\(SqlSamplesSourceDataPath\)([\w.]+)'\s*WITH \((.*?)\);", text, re.S
    ):
        settings = dict(re.findall(r"(\w+)\s*=\s*'([^']*)'", options))
        tables[name]["file"] = file
        tables[name]["field"] = "\t" if settings["FIELDTERMINATOR"] == "\\t" else settings["FIELDTERMINATOR"]
        tables[name]["row"] = r"&\|\r?\n" if settings["ROWTERMINATOR"].startswith("&|") else r"\r?\n"

    for name, body in re.findall(r"ALTER TABLE \[\w+\]\.\[(\w+)\] (?:WITH CHECK )?ADD(.*?);", text, re.S):
        key = re.search(r"PRIMARY KEY (?:NON)?CLUSTERED\s*\((.*?)\)", body, re.S)
        if key and name in tables:
            tables[name]["primary_key"] = _names(key.group(1))
        for columns, target, target_columns in re.findall(
            r"FOREIGN KEY\s*\((.*?)\)\s*REFERENCES \[\w+\]\.\[(\w+)\]\s*\((.*?)\)", body, re.S
        ):
            tables[name]["foreign_keys"].append(
                {"columns": _names(columns), "references": target, "ref_columns": _names(target_columns)}
            )

    for words, name, column in re.findall(
        r"N'MS_Description', N'(.*?)', N'SCHEMA', \[\w+\], N'TABLE', \[(\w+)\], (?:N'COLUMN', \[(\w+)\]|NULL, NULL);", text
    ):
        if name not in tables:
            continue
        words = words.replace("''", "'").strip()
        if not column:
            tables[name]["description"] = words
        for entry in tables[name]["columns"]:
            if entry["name"] == column:
                entry["description"] = words
    return {name: table for name, table in tables.items() if "file" in table}  # only tables that ship with data


def read_rows(raw: bytes, field: str, row: str, width: int) -> list[list[str | None]] | None:
    """Split a file the way BULK INSERT does: each record is ``width - 1`` fields ended by the field
    terminator, then one field ended by the row terminator. A line break inside an earlier field is
    data, not the end of the record. Returns None if the text does not divide into such records."""
    text = raw.decode("utf-8-sig").replace("\x00", "")
    end_of_row = re.compile(row)
    records, position = [], 0
    while position < len(text):
        values = []
        for _ in range(width - 1):
            stop = text.find(field, position)
            if stop == -1:
                return None
            values.append(text[position:stop])
            position = stop + len(field)
        last = end_of_row.search(text, position)
        if last is None:
            if text[position:].strip() == "" and not values:
                break
            values.append(text[position:])
            position = len(text)
        else:
            values.append(text[position : last.start()])
            position = last.end()
        if any(field in value for value in values[-1:]):
            return None  # the last field still holds a field terminator: the width is wrong
        records.append([value if value != "" else None for value in values])
    return records


def build(zip_path: Path = ZIP_PATH, db_path: Path = DB_PATH) -> dict:
    archive = zipfile.ZipFile(zip_path)
    tables = parse_script(archive.read("instawdb.sql").decode("utf-8-sig"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)
    con = duckdb.connect(str(db_path))
    for name, table in tables.items():
        raw = archive.read(table["file"])
        # Some files carry the computed columns and some leave them out; the script does not say which.
        layouts = [table["columns"], [c for c in table["columns"] if not c["computed"]]]
        problem = "no layout fits"
        for columns in layouts[: 2 if len(layouts[0]) != len(layouts[1]) else 1]:
            rows = read_rows(raw, table["field"], table["row"], len(columns))
            if rows is None:
                continue
            frame = pd.DataFrame(rows, columns=[f"c{i}" for i in range(len(columns))], dtype="object")
            con.register("frame", frame)
            selected, kept = [], []
            for position, column in enumerate(columns):
                if column["type"] is None:
                    if column["source_type"] not in SKIPPED:
                        raise SystemExit(f"{name}.{column['name']}: no mapping for type {column['source_type']}")
                    continue
                value = f"c{position}"
                if column["type"] == "TIME":
                    value = f"LEFT({value}, 15)"  # SQL Server writes 7 fractional digits, DuckDB reads 6
                selected.append(f'CAST({value} AS {column["type"]}) AS "{column["name"]}"')
                kept.append(column)
            try:
                con.execute(f'CREATE TABLE "{name}" AS SELECT {", ".join(selected)} FROM frame')
            except duckdb.Error as err:  # values do not fit the column types: wrong layout
                problem = str(err).splitlines()[0]
                continue
            table["rows"] = len(rows)
            table["skipped"] = [c["name"] for c in columns if c["type"] is None]
            table["columns"] = kept
            break
        else:
            raise SystemExit(f"{name}: could not load {table['file']} ({problem})")
    con.execute("CHECKPOINT")
    con.close()
    return tables


def schema_document(tables: dict) -> dict:
    """What gets committed: structure and Microsoft's descriptions, no data."""
    out = {}
    for name, table in tables.items():
        out[name] = {
            "area": table["area"],
            "description": table["description"],
            "rows": table["rows"],
            "primary_key": table["primary_key"],
            "columns": [
                {"name": c["name"], "type": c["type"], "description": c.get("description", "")} for c in table["columns"]
            ],
            "foreign_keys": [
                fk for fk in table["foreign_keys"] if fk["references"] in tables
            ],
        }
    return {
        "source": URL,
        "sha256": SHA256,
        "license": "MIT, Copyright (c) Microsoft Corporation. Table and column descriptions are Microsoft's.",
        "tables": out,
    }


def main() -> None:
    tables = build(download())
    SCHEMA_PATH.write_text(json.dumps(schema_document(tables), indent=1, ensure_ascii=False) + "\n")
    total = sum(t["rows"] for t in tables.values())
    skipped = sum(len(t["skipped"]) for t in tables.values())
    print(f"Built {DB_PATH.relative_to(ROOT)}: {len(tables)} tables, {total:,} rows ({skipped} binary columns left out)")
    print(f"Wrote {SCHEMA_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.exit(main())
