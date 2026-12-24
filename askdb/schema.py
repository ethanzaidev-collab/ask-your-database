"""Schema documents for a large database, and the lookup of the tables a question needs.

With four tables the whole schema fits in every prompt. With sixty-eight it should not:
it costs tokens on every question and buries the relevant columns. This module holds the
tables, columns, keys and descriptions of such a database and, for one question, picks
the tables worth showing in full. Every table is still listed by name and description,
and the model can ask for the columns of any table that was not picked.

The lookup is plain word overlap (no embedding model): the question's words are matched
against table and column names, their descriptions, the values of low-cardinality text
columns, and the metrics and dimensions of the governed catalog. Tables that connect two
picked tables through foreign keys are added, so a join path is never shown with a hole.
"""

from __future__ import annotations

import json
import math
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .db import _safe_value
from .verified import _STOPWORDS, _stem

SHOWN_VALUES = 12  # at most this many values of a column are printed
INDEXED_VALUES = 60  # columns with up to this many distinct values can be matched by value
MAX_LABEL = 40  # longer values are free text (reviews, XML), not labels worth matching or showing
COMMON_SHARE = 0.6  # a column name found in this share of all tables is listed once, not per table
_WORD = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])")
_GENERIC = frozenset({"return", "name", "number", "total", "many", "most", "show", "list", "count", "per", "what", "each"})


def words(text: str) -> set[str]:
    """Stemmed words of a text. CamelCase and snake_case names are split: SalesOrderHeader -> sale, order, header."""
    found = {_stem(w.lower()) for w in _WORD.findall(text.replace("_", " "))}
    return {w for w in found if len(w) > 1 and w not in _STOPWORDS and w not in _GENERIC}


@dataclass(frozen=True)
class ColumnDoc:
    name: str
    type: str
    description: str = ""


@dataclass(frozen=True)
class ForeignKey:
    columns: tuple[str, ...]
    references: str
    ref_columns: tuple[str, ...]


@dataclass(frozen=True)
class TableDoc:
    name: str
    area: str
    description: str
    rows: int
    primary_key: tuple[str, ...]
    columns: tuple[ColumnDoc, ...]
    foreign_keys: tuple[ForeignKey, ...]


# How much a matching word counts, by where it was found.
_WEIGHTS = {"table": 3.0, "catalog": 2.5, "value": 2.0, "table_description": 1.5, "column": 1.0, "column_description": 0.5}


class SchemaDocs:
    def __init__(self, data: dict[str, Any]) -> None:
        self.tables: dict[str, TableDoc] = {}
        for name, t in data["tables"].items():
            self.tables[name.lower()] = TableDoc(
                name=name,
                area=str(t.get("area", "")),
                description=str(t.get("description", "")),
                rows=int(t.get("rows", 0)),
                primary_key=tuple(t.get("primary_key", [])),
                columns=tuple(ColumnDoc(c["name"], c["type"], c.get("description", "")) for c in t["columns"]),
                foreign_keys=tuple(
                    ForeignKey(tuple(f["columns"]), f["references"], tuple(f["ref_columns"]))
                    for f in t.get("foreign_keys", [])
                ),
            )
        counts: dict[str, int] = {}
        for table in self.tables.values():
            for column in table.columns:
                counts[column.name] = counts.get(column.name, 0) + 1
        self.common = {name for name, seen in counts.items() if seen >= COMMON_SHARE * len(self.tables)}
        self._links: dict[str, set[str]] = {name: set() for name in self.tables}
        for name, table in self.tables.items():
            for key in table.foreign_keys:
                other = key.references.lower()
                if other in self.tables and other != name:
                    self._links[name].add(other)
                    self._links[other].add(name)
        self._catalog: dict[str, set[str]] = {}  # table -> words of the metrics and dimensions built on it
        self._profiles: dict[Any, dict] = {}
        self._indexes: dict[int, dict[str, dict[str, float]]] = {}  # word index per profile, built once

    @classmethod
    def from_file(cls, path: Path | str) -> SchemaDocs:
        return cls(json.loads(Path(path).read_text()))

    def link_catalog(self, entries: list[tuple[str, set[str]]]) -> None:
        """Tell the lookup which tables each metric, dimension or verified query is built on.

        ``entries`` pairs the words that describe an item with the tables it uses, so a question
        about "revenue" finds the order tables even though no column is called revenue.
        """
        self._catalog = {}
        self._indexes = {}
        for text, tables in entries:
            for table in tables:
                if table.lower() in self.tables:
                    self._catalog.setdefault(table.lower(), set()).update(words(text))

    # --- what the database holds -----------------------------------------------------------

    def profile(self, db: Any) -> dict[tuple[str, str], Any]:
        """Values of low-cardinality text columns and ranges of date columns, read once per database and user."""
        grant = getattr(db, "grant", None)
        key = (db.label, grant.user if grant else None)
        if key in self._profiles:
            return self._profiles[key]
        present = db.table_names()
        found: dict[tuple[str, str], Any] = {}
        for name, table in self.tables.items():
            if name not in present:
                continue
            texts = [c for c in table.columns if c.type == "VARCHAR" and c.name not in self.common]
            dates = [c for c in table.columns if c.type in ("DATE", "TIMESTAMP") and c.name not in self.common]
            if not texts and not dates:
                continue
            parts = [f'COUNT(DISTINCT "{c.name}")' for c in texts]
            parts += [part for c in dates for part in (f'MIN("{c.name}")', f'MAX("{c.name}")')]
            try:
                row = db.run(f'SELECT {", ".join(parts)} FROM "{table.name}"', 1)[1][0]
            except Exception:  # a column the user may not see, or a table that has changed: show no values
                continue
            for column, distinct in zip(texts, row[: len(texts)], strict=True):
                if 0 < distinct <= INDEXED_VALUES:
                    values = db.run(
                        f'SELECT DISTINCT "{column.name}" FROM "{table.name}" WHERE "{column.name}" IS NOT NULL ORDER BY 1',
                        INDEXED_VALUES,
                    )[1]
                    labels = [str(v[0]) for v in values]
                    if max(len(label) for label in labels) <= MAX_LABEL:  # long free text is not a set of labels
                        found[(name, column.name)] = labels
            for position, column in enumerate(dates):
                low, high = row[len(texts) + 2 * position], row[len(texts) + 2 * position + 1]
                if low is not None:
                    found[(name, column.name)] = (str(low)[:10], str(high)[:10])
        self._profiles[key] = found
        return found

    # --- picking tables for a question --------------------------------------------------------

    def _documents(self, profile: dict) -> dict[str, dict[str, float]]:
        """For each table, the weight of every word that describes it."""
        if id(profile) in self._indexes:
            return self._indexes[id(profile)]
        docs: dict[str, dict[str, float]] = {}
        for name, table in self.tables.items():
            weights: dict[str, float] = {}

            def add(text: str, kind: str, weights=weights) -> None:
                for word in words(text):
                    weights[word] = max(weights.get(word, 0.0), _WEIGHTS[kind])

            add(table.name, "table")
            add(table.description, "table_description")
            for column in table.columns:
                if column.name in self.common:
                    continue
                add(column.name, "column")
                add(column.description, "column_description")
                values = profile.get((name, column.name))
                if isinstance(values, list):
                    add(" ".join(values), "value")
            for word in self._catalog.get(name, ()):
                weights[word] = max(weights.get(word, 0.0), _WEIGHTS["catalog"])
            docs[name] = weights
        if any(profile is kept for kept in self._profiles.values()):  # only profiles this object keeps alive
            self._indexes[id(profile)] = docs
        return docs

    def path(self, start: str, goal: str, longest: int = 3) -> list[str]:
        """The shortest chain of foreign keys between two tables, or [] if it needs more than ``longest`` steps."""
        seen, queue = {start: [start]}, deque([start])
        while queue:
            here = queue.popleft()
            if here == goal:
                return seen[here]
            if len(seen[here]) > longest:
                continue
            for other in sorted(self._links[here]):
                if other not in seen:
                    seen[other] = seen[here] + [other]
                    queue.append(other)
        return []

    def select(
        self,
        text: str,
        profile: dict | None = None,
        k: int = 8,
        limit: int = 14,
        extra: tuple[str, ...] | list[str] = (),
        hidden: frozenset[str] | set[str] = frozenset(),
    ) -> list[str]:
        """Table names (as written in the database) worth showing in full for this text, best first."""
        docs = self._documents(profile or {})
        seen_in: dict[str, int] = {}
        for weights in docs.values():
            for word in weights:
                seen_in[word] = seen_in.get(word, 0) + 1
        asked = words(text)
        scored = []
        for position, (name, weights) in enumerate(docs.items()):
            if name in hidden:
                continue
            score = sum(weights[w] * math.log(1 + len(docs) / seen_in[w]) for w in asked & set(weights))
            if score > 0:
                scored.append((-score, position, name))
        ranked = [name for _, _, name in sorted(scored)]
        picked = [t.lower() for t in extra if t.lower() in self.tables and t.lower() not in hidden]
        picked += [name for name in ranked[:k] if name not in picked]
        # Fill holes in join paths between the strongest picks.
        anchors = picked[: max(len(extra), 0) + 5]
        for i, first in enumerate(anchors):
            for second in anchors[i + 1 :]:
                for bridge in self.path(first, second)[1:-1]:
                    if bridge not in picked and bridge not in hidden and len(picked) < limit:
                        picked.append(bridge)
        return [self.tables[name].name for name in picked[:limit]]

    def known(self, names: Any, hidden: frozenset[str] | set[str] = frozenset()) -> list[str]:
        """The entries of ``names`` that are real, visible tables, as written in the database."""
        if not isinstance(names, list):
            return []
        return [self.tables[n.lower()].name for n in names if isinstance(n, str) and n.lower() in self.tables and n.lower() not in hidden]

    # --- what the model is shown --------------------------------------------------------------------

    def directory_text(
        self, hidden: frozenset[str] | set[str] = frozenset(), uncounted: frozenset[str] | set[str] = frozenset()
    ) -> str:
        """One line per table. ``uncounted`` tables are listed without their size: the stored figure
        counts every row, which a user who may see only some of them should not learn."""
        lines = []
        for name, table in self.tables.items():
            if name in hidden:
                continue
            note = f": {table.description}" if table.description else ""
            size = table.area if name in uncounted else f"{table.area}, {table.rows} rows"
            lines.append(f"- {table.name} ({size}){note}")
        return "\n".join(lines)

    def detail_text(
        self,
        names: list[str],
        profile: dict | None = None,
        hidden: frozenset[str] | set[str] = frozenset(),
        hidden_columns: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
        uncounted: frozenset[str] | set[str] = frozenset(),
    ) -> str:
        profile = profile or {}
        lines = []
        for wanted in names:
            table = self.tables.get(wanted.lower())
            if table is None or wanted.lower() in hidden:
                continue
            note = f" {table.description}" if table.description else ""
            size = "" if wanted.lower() in uncounted else f" ({table.rows} rows)"
            lines.append(f"Table {table.name}{size}.{note}")
            targets = {
                key.columns[0]: f"{key.references}.{key.ref_columns[0]}" for key in table.foreign_keys if len(key.columns) == 1
            }
            for column in table.columns:
                if column.name in self.common or (table.name.lower(), column.name.lower()) in hidden_columns:
                    continue
                line = f"  - {column.name} {column.type}"
                if column.name in table.primary_key:
                    line += " [key]"
                if column.name in targets and targets[column.name].split(".")[0].lower() not in hidden:
                    line += f" -> {targets[column.name]}"
                seen = profile.get((table.name.lower(), column.name))
                if isinstance(seen, list):
                    shown = ", ".join(_safe_value(v) for v in seen[:SHOWN_VALUES])
                    more = f" and {len(seen) - SHOWN_VALUES} more" if len(seen) > SHOWN_VALUES else ""
                    line += f" values: {shown}{more}"
                elif isinstance(seen, tuple):
                    line += f" range: {seen[0]} to {seen[1]}"
                if column.description:
                    line += f". {column.description}"
                lines.append(line)
            for key in table.foreign_keys:
                if len(key.columns) > 1 and key.references.lower() not in hidden:
                    lines.append(f"  join: ({', '.join(key.columns)}) -> {key.references}({', '.join(key.ref_columns)})")
        return "\n".join(lines)

    def prompt_text(
        self,
        names: list[str],
        profile: dict | None = None,
        hidden: frozenset[str] | set[str] = frozenset(),
        hidden_columns: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset(),
        uncounted: frozenset[str] | set[str] = frozenset(),
    ) -> str:
        """The schema section of the prompt: every table by name, and the picked ones in full."""
        visible = len(self.tables) - len([t for t in self.tables if t in hidden])
        common = ", ".join(sorted(self.common))
        parts = [
            f"Tables in this database ({visible}). Table and column names are written exactly as shown:\n"
            + self.directory_text(hidden, uncounted),
            "Columns of the tables most likely to matter for this question (for the SQL fallback)"
            + (f". Most tables also have these columns, left out below: {common}" if common else "")
            + ":\n"
            + self.detail_text(names, profile, hidden, hidden_columns, uncounted),
            'If the question needs a table that is listed above but whose columns are not shown, do not guess its '
            'columns. Reply {"tables": ["<table name>"]} and you will be shown them.',
        ]
        return "\n\n".join(parts)
