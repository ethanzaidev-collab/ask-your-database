"""Semantic layer: governed metrics and dimensions, compiled to SQL in code.

The model never writes the SQL for a governed answer. It picks metric and
dimension names from the catalog, and this module builds the query, so the
definition of "revenue" is the same for every question and every user.
"""

from __future__ import annotations

import copy
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .schema import SchemaDocs
from .verified import VerifiedLibrary

DEFAULT_MODEL = Path(__file__).resolve().parent.parent / "semantic" / "shop.yml"
OPERATORS = ("=", "!=", ">", ">=", "<", "<=", "in", "between", "is_null", "not_null")
MAX_LIMIT = 200


class SemanticError(ValueError):
    """The request cannot be expressed with the governed catalog."""


@dataclass(frozen=True)
class Metric:
    name: str
    description: str
    base: str
    sql: str
    tables: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()


@dataclass(frozen=True)
class Dimension:
    name: str
    description: str
    table: str
    sql: str


def _literal(value: Any) -> str:
    """Render a filter value as a SQL literal. Strings are always quoted and escaped."""
    if isinstance(value, bool) or value is None:
        raise SemanticError("filter values must be numbers or strings")
    if isinstance(value, (int, float)):
        if value != value or value in (float("inf"), float("-inf")):
            raise SemanticError("filter value is not a finite number")
        return repr(value)
    if isinstance(value, str):
        if any(ord(ch) < 32 for ch in value):
            raise SemanticError("filter value contains control characters")
        if len(value) > 200:
            raise SemanticError("filter value is too long")
        return "'" + value.replace("'", "''") + "'"
    raise SemanticError("filter values must be numbers or strings")


def _names(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise SemanticError(f'"{label}" must be a list of names')
    return list(dict.fromkeys(value))


class SemanticModel:
    def __init__(self, data: dict[str, Any], base: Path | None = None) -> None:
        self.data = data
        self.base = base  # the folder of the model file; other files it names are found from here
        self.name = str(data.get("model", "model"))
        self.rules = [str(r) for r in data.get("rules", [])]
        self.reference_sql = data.get("reference_date")
        self.dialect = str(data.get("dialect", "duckdb"))  # the dialect the model's SQL is written in
        self.dimensions = {
            name: Dimension(name, str(d.get("description", "")), d["table"], d["sql"])
            for name, d in data.get("dimensions", {}).items()
        }
        self.metrics = {
            name: Metric(
                name,
                str(m.get("description", "")),
                m["base"],
                m["sql"],
                tuple(m.get("tables", [])),
                tuple(m.get("synonyms", [])),
            )
            for name, m in data.get("metrics", {}).items()
        }
        self.verified = VerifiedLibrary(data.get("verified_queries"), self.dialect)
        # Table names are matched in lower case; SQL is written with the names as given.
        self._parents: dict[str, list[tuple[str, str, bool]]] = {}
        for join in data.get("joins", []):
            step = (join["to"], join["on"], bool(join.get("left", False)))
            self._parents.setdefault(join["from"].lower(), []).append(step)
        # A large database names a schema document; the agent then shows only the tables a question needs.
        self.schema_docs: SchemaDocs | None = None
        if data.get("schema_docs"):
            self.schema_docs = SchemaDocs.from_file((base or DEFAULT_MODEL.parent) / str(data["schema_docs"]))
            entries = [
                (" ".join([m.name.replace("_", " "), m.description, *m.synonyms]), {m.base, *m.tables})
                for m in self.metrics.values()
            ]
            entries += [(f"{d.name.replace('_', ' ')} {d.description}", {d.table}) for d in self.dimensions.values()]
            self.schema_docs.link_catalog(entries)

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_MODEL) -> SemanticModel:
        return cls(yaml.safe_load(Path(path).read_text()), Path(path).resolve().parent)

    def restricted(
        self,
        metrics: set[str],
        dimensions: set[str],
        verified: set[str],
        tables: set[str],
        mentions: set[str] = frozenset(),
    ) -> SemanticModel:
        """A copy without the named metrics, dimensions, verified queries and tables, and without
        business rules that mention one of ``mentions`` (hidden columns, written table.column)."""
        data = copy.deepcopy(self.data)
        data["rules"] = [
            r for r in data.get("rules", []) if not any(m.lower() in str(r).lower().replace('"', "") for m in mentions)
        ]
        for key, hidden in (("metrics", metrics), ("dimensions", dimensions), ("verified_queries", verified)):
            data[key] = {name: item for name, item in (data.get(key) or {}).items() if name not in hidden}
        gone = {t.lower() for t in tables}
        data["joins"] = [
            j for j in data.get("joins", []) if j["from"].lower() not in gone and j["to"].lower() not in gone
        ]
        return SemanticModel(data, self.base)

    def _paths(self, base: str) -> dict[str, list[tuple[str, str, bool]]]:
        """Join steps from ``base`` to every table reachable through many-to-one joins.

        Keys are lower-case table names. Each step is (table, condition, left): once a path
        passes an optional lookup (a LEFT join), every later step on it is a LEFT join too,
        so a row with no match is kept instead of silently dropped from the totals.
        """
        paths: dict[str, list[tuple[str, str, bool]]] = {base.lower(): []}
        queue = deque([base.lower()])
        while queue:
            table = queue.popleft()
            optional = bool(paths[table]) and paths[table][-1][2]
            for parent, on, left in self._parents.get(table, []):
                if parent.lower() not in paths:
                    paths[parent.lower()] = paths[table] + [(parent, on, left or optional)]
                    queue.append(parent.lower())
        return paths

    def reference_date(self, con: Any) -> str | None:
        """The date that "today" means for relative periods, read from the database."""
        if not self.reference_sql:
            return None
        scalar = getattr(con, "scalar", None)  # a Database, or a raw DuckDB connection
        value = scalar(self.reference_sql) if scalar else con.execute(self.reference_sql).fetchone()[0]
        return None if value is None else str(value)

    def dimensions_for(self, metric: str) -> list[str]:
        reachable = self._paths(self.metrics[metric].base)
        return [d.name for d in self.dimensions.values() if d.table.lower() in reachable]

    def catalog_text(self) -> str:
        """The catalog as the model sees it."""
        lines = ["Metrics:"]
        for m in self.metrics.values():
            also = f" Also called: {', '.join(m.synonyms)}." if m.synonyms else ""
            lines.append(f"- {m.name}: {m.description}{also}")
            usable = self.dimensions_for(m.name)
            scope = "all dimensions" if len(usable) == len(self.dimensions) else ", ".join(usable)
            lines.append(f"    works with: {scope}")
        lines.append("Dimensions:")
        lines += [f"- {d.name}: {d.description}" for d in self.dimensions.values()]
        if self.rules:
            lines.append("Business rules:")
            lines += [f"- {rule}" for rule in self.rules]
        return "\n".join(lines)

    def compile(self, request: Any) -> str:
        """Turn {"metrics", "dimensions", "filters", "order_by", "limit"} into SQL."""
        if not isinstance(request, dict):
            raise SemanticError("the semantic request must be an object")
        metric_names = _names(request.get("metrics"), "metrics")
        dim_names = _names(request.get("dimensions"), "dimensions")
        if not metric_names:
            raise SemanticError("pick at least one metric")
        for name in metric_names:
            if name not in self.metrics:
                raise SemanticError(f"unknown metric '{name}'. Known metrics: {', '.join(self.metrics)}")
        for name in dim_names:
            if name not in self.dimensions:
                raise SemanticError(
                    f"unknown dimension '{name}'. Known dimensions: {', '.join(self.dimensions)}"
                )
        metrics = [self.metrics[n] for n in metric_names]
        dims = [self.dimensions[n] for n in dim_names]

        bases = {m.base for m in metrics}
        if len(bases) > 1:
            raise SemanticError(
                "these metrics are measured on different tables ("
                + ", ".join(f"{m.name}: {m.base}" for m in metrics)
                + ") and cannot be combined in one request"
            )
        base = bases.pop()
        paths = self._paths(base)

        needed: dict[str, str] = {}
        for m in metrics:
            for table in m.tables:
                needed.setdefault(table, m.name)
        for d in dims:
            needed.setdefault(d.table, d.name)

        where: list[str] = []
        filters = request.get("filters") or []
        if not isinstance(filters, list):
            raise SemanticError('"filters" must be a list')
        for item in filters:
            if not isinstance(item, dict):
                raise SemanticError("each filter must be an object")
            dim = self.dimensions.get(str(item.get("dimension")))
            if dim is None:
                raise SemanticError(f"filters can only use dimensions; unknown: {item.get('dimension')!r}")
            op = str(item.get("op", "")).lower()
            if op not in OPERATORS:
                raise SemanticError(f"unknown filter operator {op!r}. Use one of: {', '.join(OPERATORS)}")
            value = item.get("value")
            if op in ("is_null", "not_null"):
                where.append(f"{dim.sql} IS {'NOT ' if op == 'not_null' else ''}NULL")
            elif op == "in":
                if not isinstance(value, list) or not value:
                    raise SemanticError('"in" needs a non-empty list of values')
                where.append(f"{dim.sql} IN ({', '.join(_literal(v) for v in value)})")
            elif op == "between":
                if not isinstance(value, list) or len(value) != 2:
                    raise SemanticError('"between" needs a list of two values')
                where.append(f"{dim.sql} BETWEEN {_literal(value[0])} AND {_literal(value[1])}")
            else:
                where.append(f"{dim.sql} {op} {_literal(value)}")
            needed.setdefault(dim.table, dim.name)

        joins: list[str] = []
        joined = {base.lower()}
        for table in sorted(needed):
            if table.lower() not in paths:
                raise SemanticError(
                    f"'{needed[table]}' cannot be used with {', '.join(metric_names)}: "
                    f"there is no join path from {base} to {table}"
                )
            for parent, on, left in paths[table.lower()]:
                if parent.lower() not in joined:
                    joined.add(parent.lower())
                    joins.append(f"{'LEFT JOIN' if left else 'JOIN'} {parent} ON {on}")

        select = [f"{d.sql} AS {d.name}" for d in dims] + [f"{m.sql} AS {m.name}" for m in metrics]
        parts = ["SELECT " + ", ".join(select), f"FROM {base}", *joins]
        if where:
            parts.append("WHERE " + " AND ".join(where))
        if dims:
            parts.append("GROUP BY " + ", ".join(str(i) for i in range(1, len(dims) + 1)))

        order_by = request.get("order_by") or []
        if not isinstance(order_by, list):
            raise SemanticError('"order_by" must be a list')
        outputs = dim_names + metric_names
        terms = []
        for item in order_by:
            if not isinstance(item, dict) or item.get("field") not in outputs:
                raise SemanticError(f'"order_by" fields must be one of: {", ".join(outputs)}')
            direction = str(item.get("dir", "asc")).lower()
            if direction not in ("asc", "desc"):
                raise SemanticError('"dir" must be "asc" or "desc"')
            terms.append(f"{item['field']} {direction.upper()}")
        if terms:
            parts.append("ORDER BY " + ", ".join(terms))

        limit = request.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
                raise SemanticError(f'"limit" must be a whole number from 1 to {MAX_LIMIT}')
            parts.append(f"LIMIT {limit}")
        return " ".join(parts)


def load_model(path: Path | str | None = None) -> SemanticModel:
    """Load the model at ``path``, or the one named by SEMANTIC_MODEL, or the sample."""
    return SemanticModel.from_file(path or os.environ.get("SEMANTIC_MODEL") or DEFAULT_MODEL)
