"""Verified queries: SQL an analyst has reviewed for one specific recurring question.

The model never writes or edits this SQL. It picks a query by name and supplies
parameter values; this module type-checks the values and writes them into the
SQL as literals. When a question is close to a verified query without being the
same question, the query's SQL is shown to the model as a reference, so the
fallback SQL keeps the reviewed definitions.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")
TYPES = ("integer", "date", "choice")
MAX_LISTED = 40  # larger libraries list only the entries closest to the question
MIN_MATCH = 2.2  # a query is close when it shares more than about two distinctive words with the question

_WORD = re.compile(r"[a-z]+")
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "each", "for", "from", "given", "has",
    "have", "how", "in", "is", "it", "its", "many", "much", "of", "on", "or", "our", "that", "the", "their", "them",
    "they", "this", "to", "was", "we", "were", "what", "which", "who", "with",
})


class VerifiedError(ValueError):
    """The request does not fit a verified query."""


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def _tokens(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


@dataclass(frozen=True)
class Parameter:
    name: str
    type: str
    description: str = ""
    example: Any = None
    default: Any = None
    minimum: int = 0
    maximum: int = 1_000_000
    values: tuple[str, ...] = ()

    def literal(self, value: Any) -> str:
        """Check a value and render it as a SQL literal. Nothing else ever reaches the SQL."""
        if self.type == "integer":
            if isinstance(value, str) and re.fullmatch(r"-?\d{1,9}", value.strip()):
                value = int(value.strip())
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, bool) or not isinstance(value, int):
                raise VerifiedError(f"parameter '{self.name}' must be a whole number")
            if not self.minimum <= value <= self.maximum:
                raise VerifiedError(f"parameter '{self.name}' must be from {self.minimum} to {self.maximum}")
            return str(value)
        if not isinstance(value, str):
            raise VerifiedError(f"parameter '{self.name}' must be text")
        if self.type == "date":
            try:
                return f"DATE '{date.fromisoformat(value.strip()).isoformat()}'"
            except ValueError:
                raise VerifiedError(f"parameter '{self.name}' must be a date written as YYYY-MM-DD") from None
        for option in self.values:
            if option.lower() == value.strip().lower():
                return "'" + option.replace("'", "''") + "'"
        raise VerifiedError(f"parameter '{self.name}' must be one of: {', '.join(self.values)}")

    def label(self) -> str:
        if self.type == "integer":
            return f"{self.name}: whole number from {self.minimum} to {self.maximum}"
        if self.type == "date":
            return f"{self.name}: date as YYYY-MM-DD"
        return f"{self.name}: one of {', '.join(self.values)}"


@dataclass(frozen=True)
class VerifiedQuery:
    name: str
    question: str
    description: str
    sql: str
    parameters: tuple[Parameter, ...]
    verified_by: str
    verified_at: str
    also_asked: tuple[str, ...] = ()

    @property
    def provenance(self) -> str:
        return f"reviewed by {self.verified_by} on {self.verified_at}"

    def example_params(self) -> dict[str, Any]:
        return {p.name: p.example if p.example is not None else p.default for p in self.parameters}

    def render(self, params: Any = None) -> str:
        """The query's SQL with checked parameter values written in."""
        params = {} if params is None else params
        if not isinstance(params, dict):
            raise VerifiedError('"params" must be an object of parameter values')
        known = {p.name for p in self.parameters}
        for key in params:
            if key not in known:
                listed = ", ".join(sorted(known)) or "none"
                raise VerifiedError(f"'{self.name}' has no parameter {str(key)[:40]!r}. Its parameters: {listed}")
        literals = {}
        for p in self.parameters:
            value = params.get(p.name, p.default)
            if value is None:
                raise VerifiedError(f"'{self.name}' needs a value for '{p.name}' ({p.label()})")
            literals[p.name] = p.literal(value)
        return PLACEHOLDER.sub(lambda match: literals[match.group(1)], self.sql)


def _parameter(query: str, name: str, spec: Any) -> Parameter:
    if not isinstance(spec, dict) or spec.get("type") not in TYPES:
        raise VerifiedError(f"{query}.{name}: a parameter needs a type, one of {', '.join(TYPES)}")
    parameter = Parameter(
        name=name,
        type=spec["type"],
        description=str(spec.get("description", "")),
        example=spec.get("example"),
        default=spec.get("default"),
        minimum=int(spec.get("min", 0)),
        maximum=int(spec.get("max", 1_000_000)),
        values=tuple(str(v) for v in spec.get("values", [])),
    )
    if parameter.type == "choice" and not parameter.values:
        raise VerifiedError(f"{query}.{name}: a choice parameter needs a list of values")
    sample = parameter.example if parameter.example is not None else parameter.default
    if sample is None:
        raise VerifiedError(f"{query}.{name}: give an example value (or a default)")
    for value in (parameter.example, parameter.default):
        if value is not None:
            parameter.literal(value)
    return parameter


class VerifiedLibrary:
    """The verified queries of one semantic model."""

    def __init__(self, data: Any = None, dialect: str = "duckdb") -> None:
        self.dialect = dialect
        self.queries: dict[str, VerifiedQuery] = {}
        if data is not None and not isinstance(data, dict):
            raise VerifiedError("verified_queries must be a mapping of name to query")
        for name, entry in (data or {}).items():
            self.queries[str(name)] = self._build(str(name), entry)
        self._words = {
            # The description is left out on purpose: it is long, and its common words drown the telling ones.
            q.name: _tokens(" ".join([q.name.replace("_", " "), q.question, *q.also_asked]))
            for q in self.queries.values()
        }
        total = len(self.queries)
        counts: dict[str, int] = {}
        for words in self._words.values():
            for word in words:
                counts[word] = counts.get(word, 0) + 1
        self._weight = {word: math.log(1 + total / seen) for word, seen in counts.items()}

    def _build(self, name: str, entry: Any) -> VerifiedQuery:
        if not isinstance(entry, dict):
            raise VerifiedError(f"{name}: a verified query must be a mapping")
        for key in ("question", "sql", "verified_by", "verified_at"):
            if not str(entry.get(key) or "").strip():
                raise VerifiedError(f"{name}: '{key}' is required; a query nobody signed off is not verified")
        sql = " ".join(str(entry["sql"]).split())
        specs = entry.get("parameters") or {}
        if not isinstance(specs, dict):
            raise VerifiedError(f"{name}: parameters must be a mapping of name to settings")
        parameters = tuple(_parameter(name, str(key), spec) for key, spec in specs.items())
        used, declared = set(PLACEHOLDER.findall(sql)), {p.name for p in parameters}
        if used != declared:
            raise VerifiedError(
                f"{name}: the SQL uses {sorted(used)} but the parameters are {sorted(declared)}; they must match"
            )
        query = VerifiedQuery(
            name=name,
            question=str(entry["question"]).strip(),
            description=str(entry.get("description", "")).strip(),
            sql=sql,
            parameters=parameters,
            verified_by=str(entry["verified_by"]).strip(),
            verified_at=str(entry["verified_at"]).strip(),
            also_asked=tuple(str(a) for a in entry.get("also_asked", [])),
        )
        try:
            tree = sqlglot.parse_one(query.render(query.example_params()), read=self.dialect)
        except SqlglotError as err:
            raise VerifiedError(f"{name}: the SQL does not parse: {err}") from err
        if not isinstance(tree, exp.Query):
            raise VerifiedError(f"{name}: a verified query must be a single SELECT")
        return query

    def __len__(self) -> int:
        return len(self.queries)

    def get(self, name: Any) -> VerifiedQuery:
        query = self.queries.get(name) if isinstance(name, str) else None
        if query is None:
            known = ", ".join(self.queries) or "none"
            raise VerifiedError(f"unknown verified query {str(name)[:60]!r}. Verified queries: {known}")
        return query

    def render(self, request: Any) -> tuple[VerifiedQuery, str]:
        """Turn {"name": ..., "params": {...}} into the query and its final SQL."""
        if isinstance(request, str):
            request = {"name": request}
        if not isinstance(request, dict):
            raise VerifiedError('the verified request must be an object with "name" and "params"')
        query = self.get(request.get("name"))
        return query, query.render(request.get("params"))

    def columns(self, name: str) -> list[str]:
        query = self.get(name)
        return sqlglot.parse_one(query.render(query.example_params()), read=self.dialect).named_selects

    def closest(self, text: str, k: int = 2) -> list[VerifiedQuery]:
        """The k queries that share the most telling words with the text. Plain word overlap, no model."""
        asked = _tokens(text)
        if not asked or not self.queries:
            return []
        rare = math.log(1 + len(self.queries))  # the weight of a word only one verified query uses
        scored = []
        for position, (name, words) in enumerate(self._words.items()):
            score = sum(self._weight[word] for word in asked & words)
            scored.append((-score, position, name))
        scored.sort()
        best = -scored[0][0]
        if best < MIN_MATCH * rare:
            return []  # the text shares too little with any query for its SQL to be a useful reference
        return [self.queries[name] for score, _, name in scored[:k] if -score >= 0.5 * best]

    def list_text(self, text: str = "") -> str:
        """The library as the model sees it: what each query answers, never its SQL."""
        listed = list(self.queries.values())
        if len(listed) > MAX_LISTED:
            asked = _tokens(text)
            overlap = {q.name: sum(self._weight[w] for w in asked & self._words[q.name]) for q in listed}
            listed = sorted(listed, key=lambda q: -overlap[q.name])[:MAX_LISTED]
        lines = ["Verified queries:"]
        for q in listed:
            signature = f"{q.name}({'; '.join(p.label() for p in q.parameters)})"
            detail = f" {q.description}" if q.description else ""
            lines.append(f"- {signature}: {q.question}{detail} Returns: {', '.join(self.columns(q.name))}.")
        return "\n".join(lines)

    def reference_text(self, text: str, dialect: str | None = None, k: int = 2) -> str:
        """SQL of the queries closest to the text, for the model to adapt when none fits exactly."""
        found = self.closest(text, k)
        if not found:
            return ""
        lines = [
            "Verified SQL closest to this question, shown with example parameter values. "
            "It is a reference for writing SQL when no verified query answers the question as it stands:"
        ]
        for q in found:
            example = q.example_params()
            sql = sqlglot.transpile(q.render(example), read=self.dialect, write=dialect or self.dialect)[0]
            given = ", ".join(f"{key} = {value}" for key, value in example.items())
            lines.append(f"{q.name}{f', with {given}' if given else ''}:")
            lines.append(sql)
        return "\n".join(lines)
