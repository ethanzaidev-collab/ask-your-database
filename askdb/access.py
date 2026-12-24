"""Per-user access: which tables, columns and rows each user may see.

Enforcement sits below the agent, in a wrapper around the database. Whichever
path produced a query (a verified query, the governed catalog or model-written
SQL), every reference to a restricted table is replaced by a subquery that
exposes only the rows and columns the user may see. The model is told what the
user can use, so it can answer or decline sensibly, but nothing depends on the
model obeying: a query that ignores the rules still only reaches permitted data.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from sqlglot.errors import SqlglotError

from . import db as _duck
from .database import Database, QueryError
from .guard import makes_rows_from_arguments, visible_ctes
from .semantic import SemanticError, SemanticModel, _literal

DEFAULT_POLICY = Path(__file__).resolve().parent.parent / "semantic" / "access.yml"
ATTRIBUTE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_ROLE_KEYS = {"description", "row_filters", "deny_tables", "deny_columns", "open_tables", "free_sql", "audit_log"}
_USER_KEYS = {"role", "attributes"}
_TOP_KEYS = {"version", "default_user", "roles", "users"}
# What may hang off a table reference and how the rewrite treats it. Anything else attached to a
# protected table (TABLESAMPLE, a time-travel clause, ...) is refused: dropping it silently would
# answer a different question, and carrying it inside would apply it to rows the user may not see.
_CARRIED = {"this", "alias", "db", "catalog", "joins", "pivots", "laterals", "only"}


class PolicyError(ValueError):
    """The access policy is wrong or incomplete. Raised instead of guessing, so a typo cannot open access."""


class AccessDenied(QueryError):
    """The user may not do this. A QueryError, so the agent reports it like any other failed query."""


@dataclass(frozen=True)
class TableRule:
    columns: tuple[str, ...] | None  # the columns the user may see, named as in the database; None means all
    predicates: tuple[exp.Expression, ...]  # row filters, all of which must hold


@dataclass
class Grant:
    """What one user may do, worked out for one semantic model and one database."""

    user: str
    role: str
    description: str
    model: SemanticModel  # the metrics, dimensions and verified queries this user may use
    rules: dict[str, TableRule] = field(default_factory=dict)  # restricted tables only
    denied_tables: frozenset[str] = frozenset()
    denied_columns: frozenset[tuple[str, str]] = frozenset()
    free_sql: bool = True
    audit_log: bool = False
    notes: tuple[str, ...] = ()  # the restrictions in words

    @property
    def restricted(self) -> bool:
        return bool(self.rules or self.denied_tables or not self.free_sql)

    def secure(self, database: Database) -> Database:
        return SecuredDatabase(database, self) if self.restricted else database

    def prompt_note(self) -> str:
        """What the model is told. Empty for a user without restrictions, so their prompt is unchanged."""
        if not self.restricted:
            return ""
        lines = ["Access for this user (enforced by the system; results already contain only what they may see):"]
        lines += [f"- {note}" for note in self.notes]
        lines.append(
            "Answer from what is listed above. If the question needs data this user cannot see, "
            "decline and say it is not available to them."
        )
        return "\n".join(lines)


def _render_attributes(text: str, attributes: dict[str, Any], where: str) -> str:
    def literal(match: re.Match) -> str:
        name = match.group(1)
        if name not in attributes:
            raise PolicyError(f"{where}: the filter needs the user attribute '{name}', which this user does not have")
        value = attributes[name]
        try:
            if isinstance(value, list):
                if not value:
                    raise PolicyError(f"{where}: the user attribute '{name}' is an empty list")
                return "(" + ", ".join(_literal(v) for v in value) + ")"
            return _literal(value)
        except SemanticError as err:
            raise PolicyError(f"{where}: user attribute '{name}': {err}") from err

    return ATTRIBUTE.sub(literal, text)


def _references(sql: str, dialect: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Tables and (qualifier, column) pairs that a piece of SQL mentions."""
    text = sql if sql.lstrip().upper().startswith(("SELECT", "WITH")) else f"SELECT {sql}"
    tree = sqlglot.parse_one(text, read=dialect)
    tables = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}
    columns = {(c.table.lower(), c.name.lower()) for c in tree.find_all(exp.Column)}
    return tables, columns


class AccessPolicy:
    def __init__(self, data: Any) -> None:
        if not isinstance(data, dict):
            raise PolicyError("the access policy must be a mapping")
        unknown = set(data) - _TOP_KEYS
        if unknown:
            raise PolicyError(f"unknown policy setting: {', '.join(sorted(unknown))}")
        self.roles: dict[str, dict] = data.get("roles") or {}
        self.users: dict[str, dict] = data.get("users") or {}
        self.default_user: str | None = data.get("default_user")
        if not isinstance(self.roles, dict) or not isinstance(self.users, dict) or not self.roles or not self.users:
            raise PolicyError("the access policy needs roles and users")
        for name, role in self.roles.items():
            if not isinstance(role, dict):
                raise PolicyError(f"role '{name}' must be a mapping")
            unknown = set(role) - _ROLE_KEYS
            if unknown:  # a misspelt "deny_colums" must not be silently ignored
                raise PolicyError(f"role '{name}' has unknown setting: {', '.join(sorted(unknown))}")
            for key in ("free_sql", "audit_log"):
                if key in role and not isinstance(role[key], bool):
                    raise PolicyError(f"role '{name}': {key} must be true or false")
        for user, entry in self.users.items():
            if not isinstance(entry, dict) or set(entry) - _USER_KEYS:
                raise PolicyError(f"user '{user}' may only have a role and attributes")
            if entry.get("role") not in self.roles:
                raise PolicyError(f"user '{user}' has unknown role {entry.get('role')!r}")
            if not isinstance(entry.get("attributes") or {}, dict):
                raise PolicyError(f"user '{user}': attributes must be a mapping")
        if self.default_user is not None and self.default_user not in self.users:
            raise PolicyError(f"default_user {self.default_user!r} is not a listed user")

    @classmethod
    def from_file(cls, path: Path | str) -> AccessPolicy:
        return cls(yaml.safe_load(Path(path).read_text()))

    def user_ids(self) -> list[str]:
        return list(self.users)

    def resolve_user(self, user: str | None) -> str:
        """The user to act as. No id and no default means nobody: access is refused, not widened."""
        if user is None or user == "":
            user = self.default_user
        if user is None:
            raise AccessDenied("no user was given and the policy has no default user")
        if not isinstance(user, str) or user not in self.users:
            raise AccessDenied(f"unknown user {str(user)[:80]!r}")
        return user

    def grant(self, user: str | None, model: SemanticModel, database: Database) -> Grant:
        """Work out what the user may see on this database with this semantic model."""
        user = self.resolve_user(user)
        entry = self.users[user]
        role_name = entry["role"]
        role = self.roles[role_name]
        attributes = entry.get("attributes") or {}
        where = f"role '{role_name}', user '{user}'"
        tables = database.table_names()

        def columns_of(table: str) -> list[str]:
            """The table's columns, spelled as the database spells them."""
            probe = exp.select("*").from_(exp.to_table(table)).limit(0).sql(dialect=database.dialect)
            return list(database.run(probe, 1)[0])

        denied_tables = set()
        for table in role.get("deny_tables") or []:
            if str(table).lower() not in tables:
                raise PolicyError(f"{where}: deny_tables names '{table}', which is not a table in the database")
            denied_tables.add(str(table).lower())

        denied_columns: set[tuple[str, str]] = set()
        for item in role.get("deny_columns") or []:
            table, _, column = str(item).lower().partition(".")
            if table not in tables or column not in [c.lower() for c in columns_of(table)]:
                raise PolicyError(f"{where}: deny_columns names '{item}', which is not a column in the database")
            denied_columns.add((table, column))

        own: dict[str, list[exp.Expression]] = {}
        filters = role.get("row_filters") or {}
        if not isinstance(filters, dict):
            raise PolicyError(f"{where}: row_filters must map a table to a condition")
        for table, text in filters.items():
            table = str(table).lower()
            if table not in tables:
                raise PolicyError(f"{where}: row_filters names '{table}', which is not a table in the database")
            try:
                condition = sqlglot.condition(_render_attributes(str(text), attributes, where), dialect=model.dialect)
            except SqlglotError as err:
                raise PolicyError(f"{where}: the filter on '{table}' does not parse: {err}") from err
            own.setdefault(table, []).append(condition)

        # A filter on a table also limits every table that looks it up through a many-to-one join:
        # hiding a customer must hide that customer's orders and order lines too.
        predicates = {table: list(conditions) for table, conditions in own.items()}
        inherited: dict[str, list[str]] = {}
        for child in sorted(tables):
            for parent, steps in model._paths(child).items():
                if parent == child or parent not in own:
                    continue
                first_parent, first_on, _ = steps[0]
                lookup = exp.select("1").from_(first_parent)
                for table, on, _ in steps[1:]:
                    lookup = lookup.join(table, on=on, dialect=model.dialect)
                lookup = lookup.where(first_on, dialect=model.dialect)
                for condition in own[parent]:
                    lookup = lookup.where(condition.copy())
                predicates.setdefault(child, []).append(exp.Exists(this=lookup))
                inherited.setdefault(parent, []).append(child)

        # With a schema document the foreign keys are known, so a table that points at a filtered table
        # but has no rule of its own is caught here. Leaving it readable would show rows that belong to
        # hidden ones, so the policy author has to decide: filter it, deny it, or declare it open.
        open_tables = {str(t).lower() for t in role.get("open_tables") or []}
        for table in open_tables:
            if table not in tables:
                raise PolicyError(f"{where}: open_tables names '{table}', which is not a table in the database")
        if model.schema_docs is not None:
            covered = set(predicates) | denied_tables | open_tables
            loose = sorted(
                doc.name
                for name, doc in model.schema_docs.tables.items()
                if name in tables and name not in covered and any(k.references.lower() in predicates for k in doc.foreign_keys)
            )
            if loose:
                raise PolicyError(
                    f"{where}: these tables refer to a row-filtered table but have no rule of their own: "
                    f"{', '.join(loose)}. Give each a row filter, list it under deny_tables, or under open_tables "
                    "if all of its rows may be seen."
                )

        rules: dict[str, TableRule] = {}
        for table in sorted(set(predicates) | {t for t, _ in denied_columns}):
            if table in denied_tables:
                continue
            visible = None
            hidden = {c for t, c in denied_columns if t == table}
            if hidden:
                visible = tuple(c for c in columns_of(table) if c.lower() not in hidden)
                if not visible:
                    raise PolicyError(f"{where}: every column of '{table}' is denied; deny the table instead")
            rules[table] = TableRule(visible, tuple(predicates.get(table, [])))

        notes = []
        for table, conditions in own.items():
            text = " AND ".join(c.sql(dialect=model.dialect) for c in conditions)
            also = f" This also limits {', '.join(sorted(inherited[table]))}." if inherited.get(table) else ""
            notes.append(f"Rows of {table} are limited to: {text}.{also}")
        if denied_columns:
            notes.append("Hidden columns: " + ", ".join(f"{t}.{c}" for t, c in sorted(denied_columns)) + ".")
        if denied_tables:
            notes.append("Hidden tables: " + ", ".join(sorted(denied_tables)) + ".")
        free_sql = role.get("free_sql", True)
        if not free_sql:
            notes.append("The SQL fallback is not available: use a verified query or the catalog, or decline.")

        return Grant(
            user=user,
            role=role_name,
            description=str(role.get("description", "")),
            model=_restrict_model(model, denied_tables, denied_columns),
            rules=rules,
            denied_tables=frozenset(denied_tables),
            denied_columns=frozenset(denied_columns),
            free_sql=free_sql,
            audit_log=bool(role.get("audit_log", False)),
            notes=tuple(notes),
        )


def _restrict_model(
    model: SemanticModel, denied_tables: set[str], denied_columns: set[tuple[str, str]]
) -> SemanticModel:
    """The model without anything built on a table or column the user may not see."""
    if not denied_tables and not denied_columns:
        return model
    hidden_names = {column for _, column in denied_columns}

    def blocked(sql: str, extra_tables: set[str]) -> bool:
        tables, columns = _references(sql, model.dialect)
        tables |= {t.lower() for t in extra_tables}
        if tables & denied_tables:
            return True
        for qualifier, column in columns:
            if (qualifier, column) in denied_columns:
                return True
            # A column written without its table, or through an alias: hide it if the name alone could match.
            if qualifier not in model_tables and column in hidden_names:
                return True
        return False

    # Names are compared in lower case throughout: a model may write SalesOrderHeader, a policy salesorderheader.
    model_tables = {d.table.lower() for d in model.dimensions.values()} | {m.base.lower() for m in model.metrics.values()}
    for metric in model.metrics.values():
        model_tables |= {t.lower() for t in metric.tables}
    metrics = {m.name for m in model.metrics.values() if blocked(m.sql, {m.base, *m.tables})}
    dimensions = {d.name for d in model.dimensions.values() if blocked(d.sql, {d.table})}
    verified = {q.name for q in model.verified.queries.values() if blocked(q.render(q.example_params()), set())}
    mentions = {f"{table}.{column}" for table, column in denied_columns}  # lower case; rules are matched likewise
    return model.restricted(metrics, dimensions, verified, denied_tables, mentions)


def secure_sql(sql: str, grant: Grant, dialect: str, known: set[str] | None = None) -> str:
    """Rewrite a query so it can only reach the rows and columns the user may see.

    Each reference to a restricted table becomes
    ``(SELECT <visible columns> FROM table WHERE <row filters> OFFSET 0) AS <same name>``.
    A hidden column simply does not exist for the rest of the query, and a hidden
    row cannot be counted, joined or guessed at through an aggregate.

    ``OFFSET 0`` changes no result. It stops the database from moving the rest of the query's
    conditions inside the subquery, where PostgreSQL could evaluate them on a hidden row before
    the filter removed it: a condition written to fail on such a row would then reveal it through
    the error. ``known`` is the set of tables this user may name at all; anything else is refused
    here as well, independently of the SQL check that normally runs first.

    The text that comes out is read back before it is returned. Every mention of a protected table
    in it has to be one this function put there, inside one of its own subqueries; if the count is
    off, the query is refused instead of run.
    """
    if not grant.rules and not grant.denied_tables:
        return sql
    try:
        return _secured(sql, grant, dialect, known)
    except AccessDenied:
        raise
    except Exception as err:  # noqa: BLE001 - if the rewrite fails for any reason, the query does not run
        raise AccessDenied("the query could not be read, so the access rules cannot be applied") from err


def _secured(sql: str, grant: Grant, dialect: str, known: set[str] | None) -> str:
    tree = sqlglot.parse_one(sql, read=dialect)
    protected = set(grant.rules) | grant.denied_tables
    for cte in tree.find_all(exp.CTE):
        if cte.alias_or_name.lower() in protected:
            raise AccessDenied("a query may not reuse the name of a protected table")

    ours: set[int] = set()  # table references inside the subqueries added here
    expected: dict[str, int] = {}  # how often each protected table must appear in the finished query
    for table in list(tree.find_all(exp.Table)):
        name = table.name.lower()
        if name and name in visible_ctes(table):
            continue  # a WITH query of the statement itself, not a table
        if makes_rows_from_arguments(table):
            continue  # generate_series(...) and the like read no table
        if isinstance(table.this, exp.Func) or not name:
            raise AccessDenied("table functions are not available under access rules")
        if name in grant.denied_tables or (known is not None and name not in known):
            raise AccessDenied(f"table '{table.name}' is not available to this user")
        rule = grant.rules.get(name)
        if rule is None:
            continue
        extra = sorted(key for key, value in table.args.items() if value and key not in _CARRIED)
        if extra:
            what = "TABLESAMPLE" if extra == ["sample"] else ", ".join(extra)
            raise AccessDenied(
                f"{what} cannot be used on '{table.name}', which has access rules for this user. "
                "To take a sample, sort by RANDOM() and use LIMIT."
            )
        selected = [exp.column(c, quoted=True) for c in rule.columns] if rule.columns else [exp.Star()]
        source = exp.to_table(name)
        if table.args.get("only"):
            source.set("only", True)  # FROM ONLY t: leave out child tables, as the query asked
        inner = exp.select(*selected).from_(source)
        for predicate in rule.predicates:
            inner = inner.where(predicate.copy())
        if rule.predicates:
            inner = inner.offset(0)
        alias = table.args.get("alias")  # kept whole, so "customers AS c (id, label)" still renames columns
        wrapped = exp.Subquery(
            this=inner, alias=alias.copy() if alias is not None else exp.TableAlias(this=exp.to_identifier(name))
        )
        for part in ("joins", "pivots", "laterals"):  # "(a JOIN b)" and PIVOT hang off the table: keep them
            if table.args.get(part):
                wrapped.set(part, table.args[part])
        table.replace(wrapped)
        ours |= {id(t) for t in inner.find_all(exp.Table)}
        for inside in inner.find_all(exp.Table):
            if inside.name.lower() in protected:
                expected[inside.name.lower()] = expected.get(inside.name.lower(), 0) + 1

    # Fail closed: if any protected table is still referenced directly, refuse to run the query.
    for table in tree.find_all(exp.Table):
        if table.name.lower() in protected and id(table) not in ours:
            raise AccessDenied("the access rules could not be applied to this query")
    written = tree.sql(dialect=dialect, comments=False)
    # And once more on the text itself, which is what the database will be given.
    again = sqlglot.parse_one(written, read=dialect)
    found: dict[str, int] = {}
    for table in again.find_all(exp.Table):
        name = table.name.lower()
        if name in protected and name not in visible_ctes(table):
            found[name] = found.get(name, 0) + 1
    if found != expected:
        raise AccessDenied("the access rules could not be applied to this query")
    return written


class SecuredDatabase:
    """A database as one user may see it. Everything the agent runs goes through here."""

    def __init__(self, inner: Database, grant: Grant) -> None:
        self.inner, self.grant = inner, grant
        self.dialect, self.label = inner.dialect, inner.label
        self.last_sql: str | None = None  # the query as it was actually executed
        self._known: set[str] | None = None

    def table_names(self) -> set[str]:
        if self._known is None:
            self._known = self.inner.table_names() - self.grant.denied_tables
        return set(self._known)

    def run(self, sql: str, max_rows: int = 200, timeout_s: float = 20.0) -> tuple[list[str], list[tuple]]:
        self.last_sql = secure_sql(sql, self.grant, self.dialect, self.table_names())
        return self.inner.run(self.last_sql, max_rows, timeout_s)

    def scalar(self, sql: str) -> Any:
        try:
            rows = self.run(sql, 1)[1]
        except QueryError:
            return None
        return rows[0][0] if rows else None

    def schema_text(self, max_values: int = 12) -> str:
        """The inner description, minus what is hidden, with counts and sample values the user may see."""
        lines, table, skip = [], "", False
        for line in self.inner.schema_text().splitlines():
            if line.startswith("Table "):
                table = line.split()[1].lower()
                skip = table in self.grant.denied_tables
                if skip:
                    continue
                if table in self.grant.rules:
                    count = self.scalar(f'SELECT COUNT(*) FROM "{table}"')
                    line = f"Table {table} ({count} rows)"
                lines.append(line)
                continue
            if skip or not line.startswith("  - "):
                continue
            column, _, rest = line[4:].partition(" ")
            if (table, column.lower()) in self.grant.denied_columns:
                continue
            if table in self.grant.rules:
                dtype = rest.split(" values: ")[0].split(" range: ")[0]
                line = f"  - {column} {dtype}"
                if " values: " in rest:
                    found = self.run(f'SELECT DISTINCT "{column}" FROM "{table}" ORDER BY 1', max_values + 1)[1]
                    if 0 < len(found) <= max_values:
                        line += " values: " + ", ".join(_duck._safe_value(v[0]) for v in found)
                elif " range: " in rest:
                    low, high = self.run(f'SELECT MIN("{column}"), MAX("{column}") FROM "{table}"', 1)[1][0]
                    if low is not None:
                        line += f" range: {low} to {high}"
            lines.append(line)
        return "\n".join(lines)

    def session(self) -> SecuredDatabase:
        return SecuredDatabase(self.inner.session(), self.grant)

    def close(self) -> None:
        self.inner.close()


def load_policy(path: Path | str | None = None, model: SemanticModel | None = None) -> AccessPolicy | None:
    """The policy at ``path``, or the one named by ACCESS_POLICY, or the one the semantic model names.

    Returns None when the model names no policy: that database then has no per-user rules.
    A policy that was asked for but cannot be found is an error, never a reason to run without one.
    """
    chosen = path or os.environ.get("ACCESS_POLICY")
    if not chosen:
        if model is None:
            from .semantic import load_model

            model = load_model()
        named = model.data.get("access_policy")
        if not named:
            return None
        chosen = (model.base or DEFAULT_POLICY.parent) / str(named)
    if not Path(chosen).exists():
        raise PolicyError(f"access policy not found: {chosen}")
    return AccessPolicy.from_file(chosen)
