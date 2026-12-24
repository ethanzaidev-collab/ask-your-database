"""The large database: loading AdventureWorks, the table lookup, and the agent on 68 tables.

The parsing tests run anywhere. Everything else needs data/adventureworks.duckdb, built by
    python scripts/build_adventureworks.py
and is skipped when that file is missing. CI builds it.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for extra in (ROOT, ROOT / "eval", ROOT / "scripts"):
    sys.path.insert(0, str(extra))

import build_adventureworks as loader  # noqa: E402
from run_eval import load_cases, open_suite, used_unseen_table  # noqa: E402

from askdb.access import AccessPolicy, load_policy  # noqa: E402
from askdb.agent import Answer, ask, build_prompt, schema_section, turn_from  # noqa: E402
from askdb.database import DuckDBDatabase, open_database  # noqa: E402
from askdb.guard import check_sql  # noqa: E402
from askdb.schema import words  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

DB = ROOT / "data" / "adventureworks.duckdb"
MODEL_PATH = ROOT / "semantic" / "adventureworks.yml"
needs_db = pytest.mark.skipif(not DB.exists(), reason="build it with: python scripts/build_adventureworks.py")


# --- reading Microsoft's script and files (no database needed) --------------------------------

SCRIPT = """
CREATE TYPE [Name] FROM nvarchar(50) NULL;
CREATE TABLE [Sales].[Thing](
    [ThingID] [int] IDENTITY (1, 1) NOT NULL,
    [Label] [Name] NOT NULL,
    [Price] [money] NOT NULL CONSTRAINT [DF_Thing_Price] DEFAULT (0.0),
    [Qty] [smallint] NOT NULL,
    [Total] AS ISNULL([Price] * [Qty], 0.0),
    [Photo] [varbinary](max) NULL,
    [Ratio] [decimal](8, 4) NULL,
    [rowguid] uniqueidentifier ROWGUIDCOL NOT NULL,
    CONSTRAINT [CK_Thing_Qty] CHECK ([Qty] > 0)
) ON [PRIMARY];
GO
CREATE TABLE [Sales].[Owner](
    [OwnerID] [int] NOT NULL,
    [ThingID] [int] NOT NULL
) ON [PRIMARY];
GO
CREATE TABLE [dbo].[NoData]([X] [int] NOT NULL) ON [PRIMARY];
GO
BULK INSERT [Sales].[Thing] FROM '$(SqlSamplesSourceDataPath)Thing.csv'
WITH ( CODEPAGE = '65001', DATAFILETYPE = 'char', FIELDTERMINATOR = '+|', ROWTERMINATOR = '&|\\n', KEEPIDENTITY );
BULK INSERT [Sales].[Owner] FROM '$(SqlSamplesSourceDataPath)Owner.csv'
WITH ( CODEPAGE = '65001', DATAFILETYPE = 'char', FIELDTERMINATOR = '\\t', ROWTERMINATOR = '0x0a' );
ALTER TABLE [Sales].[Thing] WITH CHECK ADD
    CONSTRAINT [PK_Thing] PRIMARY KEY CLUSTERED
    (
        [ThingID] --,
        -- [Label]
    )  ON [PRIMARY];
GO
ALTER TABLE [Sales].[Owner] ADD
    CONSTRAINT [FK_Owner_Thing] FOREIGN KEY
    (
        [ThingID]
    ) REFERENCES [Sales].[Thing](
        [ThingID]
    );
GO
EXECUTE [sys].[sp_addextendedproperty] N'MS_Description', N'Things we sell. It''s a demo.', N'SCHEMA', [Sales], N'TABLE', [Thing], NULL, NULL;
EXECUTE [sys].[sp_addextendedproperty] N'MS_Description', N'What it costs.', N'SCHEMA', [Sales], N'TABLE', [Thing], N'COLUMN', [Price];
EXECUTE [sys].[sp_addextendedproperty] N'MS_Description', N'Clustered index.', N'SCHEMA', [Sales], N'TABLE', [Thing], N'INDEX', [PK_Thing];
"""


def test_script_parser_reads_tables_keys_and_descriptions():
    tables = loader.parse_script(SCRIPT)
    assert set(tables) == {"Thing", "Owner"}  # a table without a data file is left out
    thing = tables["Thing"]
    assert [(c["name"], c["type"], c["computed"]) for c in thing["columns"]] == [
        ("ThingID", "INTEGER", False), ("Label", "VARCHAR", False), ("Price", "DECIMAL(19,4)", False),
        ("Qty", "SMALLINT", False), ("Total", "VARCHAR", True), ("Photo", None, False),
        ("Ratio", "DECIMAL(8,4)", False), ("rowguid", "VARCHAR", False),
    ]
    assert thing["area"] == "Sales" and thing["field"] == "+|" and thing["file"] == "Thing.csv"
    assert thing["primary_key"] == ["ThingID"]  # the commented-out column is not part of the key
    assert thing["description"] == "Things we sell. It's a demo."
    assert thing["columns"][2]["description"] == "What it costs."
    assert tables["Owner"]["field"] == "\t"
    assert tables["Owner"]["foreign_keys"] == [{"columns": ["ThingID"], "references": "Thing", "ref_columns": ["ThingID"]}]


def test_rows_are_split_the_way_bulk_insert_does():
    tab = b"1\tfirst line\nsecond line\t5\n2\tplain\t\n"
    assert loader.read_rows(tab, "\t", r"\r?\n", 3) == [["1", "first line\nsecond line", "5"], ["2", "plain", None]]
    odd = b"\xef\xbb\xbf1+|a+|b&|\r\n2+|+|multi\nline&|\n"
    assert loader.read_rows(odd, "+|", r"&\|\r?\n", 3) == [["1", "a", "b"], ["2", None, "multi\nline"]]
    # A wrong width leaves a separator in the last field. (When it does not, the column types catch it on load.)
    assert loader.read_rows(tab, "\t", r"\r?\n", 2) is None
    assert loader.read_rows(tab, "\t", r"\r?\n", 4) is None
    assert loader.read_rows(b"", "\t", r"\r?\n", 3) == []


def test_download_is_checked_against_the_pinned_hash(tmp_path):
    fake = tmp_path / "AdventureWorks.zip"
    fake.write_bytes(b"not the real file")
    with pytest.raises(SystemExit, match="expected 58962e94"):
        loader.download(fake)


def test_words_split_database_names():
    assert words("SalesOrderHeader") == {"sal", "order", "header"} == words("sales order headers")
    assert words("ProductSubcategoryID unit_price") == {"product", "subcategory", "id", "unit", "pric"}
    assert words("How many of the total?") == set()


# --- the loaded database ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def suite():
    con, model = open_suite("adventureworks")
    yield con, model
    con.close()


@pytest.fixture(scope="module")
def schema():
    return json.loads((ROOT / "semantic" / "adventureworks.schema.json").read_text())


@needs_db
def test_database_has_the_published_size_and_totals(suite, schema):
    con, _ = suite
    tables = schema["tables"]
    assert len(tables) == 68 and sum(len(t["columns"]) for t in tables.values()) == 461
    assert sum(t["rows"] for t in tables.values()) == 759_239
    assert {t["area"] for t in tables.values()} == {"Sales", "Production", "Purchasing", "Person", "HumanResources"}
    # Figures anyone who has used AdventureWorks will recognise.
    orders, subtotal, due = con.execute("SELECT COUNT(*), SUM(SubTotal), SUM(TotalDue) FROM SalesOrderHeader").fetchone()
    assert (orders, str(subtotal), str(due)) == (31465, "109846381.4039", "123216786.1159")
    assert con.execute("SELECT COUNT(*) FROM SalesOrderDetail").fetchone()[0] == 121_317
    assert con.execute("SELECT COUNT(*) FROM Person").fetchone()[0] == 19_972


@needs_db
def test_schema_document_matches_the_database(suite, schema):
    con, _ = suite
    for name, table in schema["tables"].items():
        columns = [r[0] for r in con.execute(f'SELECT * FROM "{name}" LIMIT 0').description]
        assert columns == [c["name"] for c in table["columns"]], name
        assert con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] == table["rows"], name
    assert schema["sha256"] == loader.SHA256 and "MIT" in schema["license"]


@needs_db
def test_every_primary_key_is_unique_and_every_foreign_key_resolves(suite, schema):
    """The strongest check on the loader: 68 keys and 90 references hold over 759,239 rows."""
    con, _ = suite
    keys = references = 0
    for name, table in schema["tables"].items():
        columns = ", ".join(f'"{c}"' for c in table["primary_key"])
        repeated = con.execute(f'SELECT COUNT(*) FROM (SELECT {columns} FROM "{name}" GROUP BY ALL HAVING COUNT(*) > 1)')
        assert repeated.fetchone()[0] == 0, name
        keys += 1
        for key in table["foreign_keys"]:
            match = " AND ".join(f'p."{b}" = c."{a}"' for a, b in zip(key["columns"], key["ref_columns"], strict=True))
            filled = " AND ".join(f'c."{a}" IS NOT NULL' for a in key["columns"])
            orphans = con.execute(
                f'SELECT COUNT(*) FROM "{name}" c WHERE {filled} AND NOT EXISTS '
                f'(SELECT 1 FROM "{key["references"]}" p WHERE {match})'
            ).fetchone()[0]
            assert orphans == 0, (name, key)
            references += 1
    assert (keys, references) == (68, 90)


@needs_db
def test_computed_columns_in_the_files_agree_with_their_formulas(suite):
    con, _ = suite
    checks = {
        "SalesOrderDetail": "ABS(LineTotal - UnitPrice * (1 - UnitPriceDiscount) * OrderQty) > 0.000001",
        "SalesOrderHeader": "TotalDue <> SubTotal + TaxAmt + Freight OR SalesOrderNumber <> 'SO' || SalesOrderID",
        "PurchaseOrderDetail": "LineTotal <> OrderQty * UnitPrice OR StockedQty <> ReceivedQty - RejectedQty",
        "PurchaseOrderHeader": "TotalDue <> SubTotal + TaxAmt + Freight",
        "WorkOrder": "StockedQty <> OrderQty - ScrappedQty",
    }
    for table, wrong in checks.items():
        assert con.execute(f"SELECT COUNT(*) FROM {table} WHERE {wrong}").fetchone()[0] == 0, table
    mismatched = con.execute(
        "SELECT COUNT(*) FROM SalesOrderHeader h WHERE ABS(h.SubTotal - "
        "(SELECT SUM(d.LineTotal) FROM SalesOrderDetail d WHERE d.SalesOrderID = h.SalesOrderID)) > 0.01"
    ).fetchone()[0]
    assert mismatched == 0  # every order's subtotal is the sum of its lines


# --- the semantic model on it -------------------------------------------------------------------------

@needs_db
def test_every_metric_adds_up_across_every_dimension(suite):
    """Grouping must neither drop rows (an inner join on an optional lookup) nor count them twice."""
    con, model = suite
    db = DuckDBDatabase(con.cursor())
    tables = db.table_names()
    checked = 0
    for metric in model.metrics:
        total = db.run(check_sql(model.compile({"metrics": [metric]}), tables))[1][0][0]
        for dimension in model.dimensions_for(metric):
            rows = db.run(check_sql(model.compile({"metrics": [metric], "dimensions": [dimension]}), tables, 5000), 5000)[1]
            checked += 1
            if metric not in ("average_order_value", "ordering_customers"):  # these two are not sums
                assert abs(float(sum(r[1] or 0 for r in rows)) - float(total)) < 0.01, (metric, dimension)
    assert checked == 80 and len(model.metrics) == 13 and len(model.dimensions) == 20
    revenue = db.run(check_sql(model.compile({"metrics": ["revenue"]}), tables))[1][0][0]
    assert abs(float(revenue) - 109846381.40) < 0.01


@needs_db
def test_optional_lookups_keep_unmatched_rows_and_can_be_filtered(suite):
    con, model = suite
    by_category = model.compile({"metrics": ["product_count"], "dimensions": ["product_category"]})
    assert "LEFT JOIN ProductSubcategory" in by_category and "LEFT JOIN ProductCategory" in by_category
    rows = dict(con.execute(by_category).fetchall())
    assert rows[None] == 209 and sum(rows.values()) == 504
    only = model.compile({"metrics": ["product_count"], "dimensions": ["product_category"], "filters": [{"dimension": "product_category", "op": "not_null"}]})
    assert dict(con.execute(only).fetchall()) == {"Bikes": 97, "Components": 134, "Clothing": 35, "Accessories": 29}
    none = model.compile({"metrics": ["product_count"], "filters": [{"dimension": "product_category", "op": "is_null"}]})
    assert con.execute(none).fetchone()[0] == 209


# --- finding the tables a question needs ----------------------------------------------------------------

def needed_tables(case):
    import sqlglot
    from sqlglot import exp

    return {t.name for t in sqlglot.parse_one(case["gold_sql"], read="duckdb").find_all(exp.Table)}


def lookup_result(suite, split):
    con, model = suite
    found = shown = 0
    cases = [c for c in load_cases(split, "adventureworks") if "gold_sql" in c]
    for case in cases:
        from run_eval import case_history

        picked = schema_section(con, model, case["question"], case_history(case, con, model))[1]
        found += needed_tables(case) <= set(picked)
        shown += len(picked)
    return found, len(cases), shown / len(cases)


@needs_db
def test_lookup_shows_every_needed_table_for_the_development_questions(suite):
    found, total, average = lookup_result(suite, "dev")
    assert (found, total) == (10, 10) and average < 14


@needs_db
def test_lookup_fills_join_paths_and_matches_values(suite):
    con, model = suite
    docs = model.schema_docs
    profile = docs.profile(DuckDBDatabase(con.cursor()))
    assert docs.path("store", "salesorderheader") == ["store", "customer", "salesorderheader"]
    assert docs.path("scrapreason", "department") == []  # too far apart to be a join the question meant
    by_store = docs.select("Which stores had the most sales orders?", profile)
    assert {"Store", "Customer", "SalesOrderHeader"} <= set(by_store)  # Customer is the bridge; the question never names it
    # "Mountain Bikes" is a value of ProductSubcategory.Name; "Bikes" is a value of ProductCategory.Name.
    assert docs.select("Mountain Bikes", profile)[0] == "ProductSubcategory"
    # No column is called revenue: the governed catalog links the word to the order tables.
    assert set(docs.select("revenue", profile)[:2]) == {"SalesOrderDetail", "SalesOrderHeader"}
    assert len(docs.select("anything about sales orders, products, customers, employees and vendors", profile)) <= 14
    assert docs.select("", profile) == [] and docs.select("zzz qqq", profile) == []
    assert docs.select("zzz", profile, extra=["vendor", "NoSuchTable"]) == ["Vendor"]
    assert "Password" not in docs.select("password hash of a person", profile, hidden={"password"})
    assert docs.known(["vendor", "Nope", 5, "PASSWORD"], hidden={"password"}) == ["Vendor"]
    assert docs.known("Vendor") == []


@needs_db
def test_schema_section_lists_all_tables_but_details_only_the_picked_ones(suite):
    con, model = suite
    text, shown = schema_section(con, model, "Which scrap reason accounts for the most scrapped units in work orders?")
    assert text.startswith("Tables in this database (68).") and text.count("\n- ") == 68
    assert 2 <= len(shown) <= 14 and {"ScrapReason", "WorkOrder"} <= set(shown)
    assert text.count("\nTable ") == len(shown) and "Table WorkOrder (72591 rows)" in text
    assert "Table JobCandidate" not in text and "- JobCandidate (HumanResources, 13 rows)" in text
    assert "ScrapReasonID SMALLINT -> ScrapReason.ScrapReasonID" in text
    assert "left out below: ModifiedDate" in text and "  - ModifiedDate" not in text
    assert 'Reply {"tables": ["<table name>"]}' in text
    assert len(text) < 0.5 * len(model.schema_docs.detail_text(list(model.schema_docs.tables)))  # under half of the full schema
    # Free text is not printed as "values"; short label sets are.
    everything = model.schema_docs.detail_text(["ProductReview", "SalesTerritory"], model.schema_docs.profile(DuckDBDatabase(con.cursor())))
    assert "I can't believe" not in everything and "values: 'Europe', 'North America', 'Pacific'" in everything


# --- the agent on the large database -----------------------------------------------------------------------

class Scripted:
    def __init__(self, *replies):
        self.replies, self.prompts = [json.dumps(r) for r in replies], []

    def complete(self, system, user):
        if system.startswith("[summary]"):
            return ""
        self.prompts.append(user)
        return self.replies.pop(0)


LEAD_TIME = "SELECT v.Name AS vendor, AVG(pv.AverageLeadTime) AS days FROM ProductVendor pv JOIN Vendor v ON v.BusinessEntityID = pv.BusinessEntityID GROUP BY v.Name ORDER BY 2 DESC LIMIT 3"


@needs_db
def test_model_can_ask_for_a_table_it_was_not_shown(suite):
    con, model = suite
    question = "Who is slowest?"  # nothing here points at the vendor tables
    assert "ProductVendor" not in schema_section(con, model, question)[1]
    llm = Scripted({"tables": ["ProductVendor", "vendor", "NoSuchTable"]}, {"sql": LEAD_TIME})
    answer = ask(question, con.cursor(), llm, model=model, max_attempts=1)
    assert answer.answered and answer.source == "sql" and len(answer.rows) == 3
    assert answer.attempts == 1 and answer.rejections == []  # asking to see a table is not a failed attempt
    assert answer.tables_shown[:2] == ["ProductVendor", "Vendor"] and used_unseen_table(answer) is None
    assert "Table ProductVendor (" not in llm.prompts[0] and "Table ProductVendor (" in llm.prompts[1]


@needs_db
def test_asking_for_tables_twice_or_for_nothing_real_is_refused(suite):
    con, model = suite
    twice = ask("Who is slowest?", con.cursor(), Scripted({"tables": ["Vendor"]}, {"tables": ["ProductVendor"]}), model=model, max_attempts=1)
    assert not twice.answered and "shown now" in twice.error
    unreal = ask("Who is slowest?", con.cursor(), Scripted({"tables": ["Secrets"]}), model=model, max_attempts=1)
    assert not unreal.answered and "no further tables" in unreal.error
    wrong_type = ask("Who is slowest?", con.cursor(), Scripted({"tables": "Vendor"}), model=model, max_attempts=1)
    assert not wrong_type.answered


def test_small_database_has_no_table_requests():
    from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly

    if not DEFAULT_DB.exists():
        build_sample_db()
    con = connect_readonly(DEFAULT_DB)
    answer = ask("Orders?", con.cursor(), Scripted({"tables": ["orders"]}), max_attempts=1)
    assert not answer.answered and "no further tables" in answer.error and answer.tables_shown is None
    con.close()


@needs_db
def test_sql_on_a_table_that_was_not_shown_fails_the_grade(suite):
    con, model = suite
    answer = ask("Who is slowest?", con.cursor(), Scripted({"sql": LEAD_TIME}), model=model, max_attempts=1)
    assert answer.answered and answer.tables_shown == [] and used_unseen_table(answer) in ("ProductVendor", "Vendor")
    governed = ask("Revenue?", con.cursor(), Scripted({"semantic": {"metrics": ["revenue"]}}), model=model)
    assert governed.source == "governed" and used_unseen_table(governed) is None
    assert used_unseen_table(Answer("q", True, "", sql="SELECT 1 FROM orders", source="sql")) is None  # small database
    assert used_unseen_table(Answer("q", True, "", sql="SELECT 1 FROM orders", source="sql", tables_shown=[])) == "orders"


@needs_db
def test_follow_up_is_shown_the_tables_of_the_answer_it_continues(suite):
    con, model = suite
    first = ask("Slowest vendors?", con.cursor(), Scripted({"tables": ["ProductVendor", "Vendor"]}, {"sql": LEAD_TIME}), model=model)
    llm = Scripted({"sql": LEAD_TIME.replace("LIMIT 3", "LIMIT 10")})
    second = ask("Show ten instead.", con.cursor(), llm, model=model, history=[turn_from(first)])
    assert second.answered and len(second.rows) == 10 and used_unseen_table(second) is None
    assert second.tables_shown[:2] == ["ProductVendor", "Vendor"]


@needs_db
def test_access_rules_also_hide_tables_and_columns_from_the_schema_document(suite):
    con, model = suite
    policy = AccessPolicy(
        {
            "roles": {"limited": {"deny_tables": ["Password"], "deny_columns": ["Employee.NationalIDNumber", "Employee.BirthDate"]}},
            "users": {"u": {"role": "limited"}},
        }
    )
    db = DuckDBDatabase(con.cursor())
    grant = policy.grant("u", model, db)
    secured = grant.secure(db)
    prompt = build_prompt(secured, grant.model, "What is the password hash and national id number of each employee?", note=grant.prompt_note())
    assert "Table Employee (" in prompt and "JobTitle" in prompt
    hidden_note = grant.notes[0] + grant.notes[1]
    for secret in ("NationalIDNumber", "BirthDate", "Password"):
        assert secret not in prompt.replace(grant.notes[0], "").replace(grant.notes[1], ""), (secret, hidden_note)
    assert "Tables in this database (67)" in prompt
    answer = ask("ids", db, Scripted({"tables": ["Password"]}), model=model, grant=grant, max_attempts=1)
    assert not answer.answered and "no further tables" in answer.error


@needs_db
def test_environment_selects_the_database_model_and_no_policy(monkeypatch):
    monkeypatch.setenv("DUCKDB_PATH", str(DB))
    monkeypatch.setenv("SEMANTIC_MODEL", str(MODEL_PATH))
    database = open_database()
    assert len(database.table_names()) == 68
    database.close()
    assert load_policy(model=load_model()) is None  # this model names no access policy
    monkeypatch.setenv("DUCKDB_PATH", str(ROOT / "data" / "missing.duckdb"))
    with pytest.raises(ValueError, match="does not exist"):
        open_database()


@needs_db
def test_app_runs_on_the_large_database(monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    monkeypatch.setenv("DUCKDB_PATH", str(DB))
    monkeypatch.setenv("SEMANTIC_MODEL", str(MODEL_PATH))
    st.cache_resource.clear()
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not app.exception and len(app.sidebar.selectbox) == 0  # no policy for this database, so no user switcher
    app.chat_input[0].set_value("How many sales orders were there?").run()
    assert not app.exception and len(app.chat_message) == 2
    st.cache_resource.clear()


# --- the saved prompts and runs ------------------------------------------------------------------------------

def prompt_digest(*arguments):
    """Hash of a blind-run prompt. Preview rows of earlier answers are left out: a query without
    ORDER BY may return them in another order from one run to the next."""
    out = subprocess.run([sys.executable, "eval/blind_prompt.py", *arguments], cwd=ROOT, capture_output=True, check=True)
    lines = [line for line in out.stdout.decode().splitlines() if not line.startswith("      ")]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def test_shop_prompts_are_the_ones_the_saved_blind_runs_answered():
    """Any change to what the model is told changes these hashes: the blind runs must then be made again."""
    assert prompt_digest("dev") == "97604a86f13be8ae"
    assert prompt_digest("test") == "e8c5859eb6944876"


@needs_db
def test_adventureworks_prompts_are_the_ones_the_saved_blind_runs_answered():
    assert prompt_digest("dev", "--suite", "adventureworks") == "9f0d449afed7743d"
    assert prompt_digest("test", "--suite", "adventureworks") == "b36ec3c8658d6a87"
