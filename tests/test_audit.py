"""Audit log: what is recorded, what is not, and whether tampering shows."""

import json
import subprocess
import sys
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb.access import load_policy  # noqa: E402
from askdb.agent import ask  # noqa: E402
from askdb.audit import GENESIS, AuditLog, open_audit  # noqa: E402
from askdb.database import DuckDBDatabase  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.semantic import load_model  # noqa: E402

MODEL = load_model()
POLICY = load_policy()


@pytest.fixture(scope="module")
def full():
    if not DEFAULT_DB.exists():
        build_sample_db()
    database = DuckDBDatabase(connect_readonly(DEFAULT_DB))
    yield database
    database.close()


@pytest.fixture
def log(tmp_path):
    return AuditLog(tmp_path / "nested" / "audit.jsonl")


class Scripted:
    def __init__(self, *replies):
        self.replies = [json.dumps(r) for r in replies]

    def complete(self, system, user):
        return "" if system.startswith("[summary]") else self.replies.pop(0)


def lines(log):
    return log.path.read_text().splitlines()


def core(log):
    """The verdict without the checkpoint, which differs from run to run."""
    result = log.verify()
    return {key: result[key] for key in ("ok", "entries", "problem")}


# --- the chain -----------------------------------------------------------------------------------

def test_entries_are_chained_and_verify(log):
    assert core(log) == {"ok": True, "entries": 0, "problem": None} and log.read() == []
    first = log.record(user="a", question="one")
    second = log.record(user="b", question="two")
    assert first["prev"] == GENESIS and second["prev"] == first["hash"] and len(first["hash"]) == 64
    assert core(log) == {"ok": True, "entries": 2, "problem": None}
    assert [e["question"] for e in log.read()] == ["one", "two"] and log.read(1)[0]["user"] == "b"
    assert datetime.fromisoformat(first["at"]).utcoffset().total_seconds() == 0


def fill(log, count=5):
    for number in range(count):
        log.record(user="u", question=f"question {number}", row_count=number)
    return lines(log)


def test_an_edited_line_is_detected(log):
    rows = fill(log)
    rows[2] = rows[2].replace("question 2", "question 9")
    log.path.write_text("\n".join(rows) + "\n")
    assert core(log) == {"ok": False, "entries": 2, "problem": "line 3 was changed after it was written"}


def test_an_edit_with_a_recomputed_hash_still_breaks_the_next_line(log):
    from askdb.audit import _digest

    rows = fill(log)
    entry = json.loads(rows[2])
    entry["row_count"] = 999
    body = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
    entry["hash"] = _digest(entry["prev"], body)
    rows[2] = json.dumps(entry, sort_keys=True)
    log.path.write_text("\n".join(rows) + "\n")
    assert log.verify()["problem"] == "line 4 does not follow the line before it"


@pytest.mark.parametrize(
    "damage, problem",
    [
        (lambda rows: rows[:2] + rows[3:], "line 3 does not follow the line before it"),  # a deleted line
        (lambda rows: [rows[1], rows[0], *rows[2:]], "line 1 does not follow the line before it"),  # reordered
        (lambda rows: rows[1:], "line 1 does not follow the line before it"),  # the start cut off
        (lambda rows: [*rows[:3], rows[2], *rows[3:]], "line 4 does not follow the line before it"),  # a repeated line
        (lambda rows: [*rows, "not json"], "line 6 is not a valid entry"),
        (lambda rows: [*rows[:4], json.dumps({"user": "u"})], "line 5 is not a valid entry"),
        (lambda rows: [*rows[:4], "[]"], "line 5 is not a valid entry"),
    ],
)
def test_other_damage_is_detected(log, damage, problem):
    log.path.write_text("\n".join(damage(fill(log))) + "\n")
    result = log.verify()
    assert not result["ok"] and result["problem"] == problem


def test_a_cut_off_tail_passes_the_chain_check_and_fails_against_a_checkpoint(log):
    """A shorter chain is still a valid chain, so the chain alone cannot show it. A checkpoint kept elsewhere can."""
    rows = fill(log)
    checkpoint = log.verify()["checkpoint"]
    assert checkpoint.startswith(f"{len(rows)}:") and log.verify(checkpoint)["ok"]
    log.path.write_text("\n".join(rows[:3]) + "\n")
    assert core(log) == {"ok": True, "entries": 3, "problem": None}
    assert log.verify(checkpoint)["problem"] == f"the log has 3 entries but the checkpoint was taken at {len(rows)}: entries are missing from the end"


def test_writing_continues_after_a_damaged_last_line_and_the_damage_stays_visible(log):
    fill(log, 2)
    with open(log.path, "a") as handle:
        handle.write("garbage that is not json\n")
    log.record(user="u", question="after")
    assert log.verify()["problem"] == "line 3 is not a valid entry" and len(lines(log)) == 4


def test_concurrent_writers_keep_one_valid_chain(log):
    other = AuditLog(log.path)  # a second writer on the same file, as another process would be

    def worker(writer, name):
        for number in range(25):
            writer.record(user=name, question=f"q{number}")

    threads = [threading.Thread(target=worker, args=(log if n % 2 else other, f"user{n}")) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert core(log) == {"ok": True, "entries": 200, "problem": None}


def test_values_are_made_plain_and_long_text_is_cut(log):
    entry = log.record(
        question="x" * 10_000,
        request={"when": date(2025, 1, 2), "amount": Decimal("1.50"), "bad": float("nan"), "big": float("inf"), "deep": {"k": ["v"] * 500}},
        rejections=("a", "b"),
    )
    assert len(entry["question"]) < 4100 and entry["question"].endswith("...[cut]")
    assert entry["request"]["when"] == "2025-01-02" and entry["request"]["amount"] == "1.50"
    assert entry["request"]["bad"] == "nan" and entry["request"]["big"] == "inf" and len(entry["request"]["deep"]["k"]) == 50
    assert entry["rejections"] == ["a", "b"] and log.verify()["ok"]
    assert len(lines(log)[0].encode()) < 262_144


def test_command_line_check(log, tmp_path):
    fill(log, 3)
    good = subprocess.run([sys.executable, "-m", "askdb.audit", str(log.path)], cwd=ROOT, capture_output=True, text=True)
    assert good.returncode == 0 and good.stdout.strip() == "3 entries verified"
    log.path.write_text(log.path.read_text().replace("question 1", "question X"))
    bad = subprocess.run([sys.executable, "-m", "askdb.audit", str(log.path)], cwd=ROOT, capture_output=True, text=True)
    assert bad.returncode == 1 and bad.stdout.startswith("BROKEN: line 2")


# --- what the agent records ----------------------------------------------------------------------------

def test_every_outcome_is_recorded_with_its_user(full, log):
    maria = POLICY.grant("maria@shop.example", MODEL, full)
    sam = POLICY.grant("sam@shop.example", MODEL, full)
    ask("Revenue by country", full.session(), Scripted({"semantic": {"metrics": ["revenue"], "dimensions": ["country"]}}), grant=maria, audit=log)
    ask("Lapsed?", full.session(), Scripted({"verified": {"name": "lapsed_customers", "params": {"days": 90}}}), grant=maria, audit=log)
    ask("Orders?", full.session(), Scripted({"sql": "SELECT COUNT(*) AS n FROM orders"}), grant=maria, audit=log, origin="test")
    ask("Top 5.", full.session(), Scripted({"clarify": "Top 5 what?", "options": ["products", "customers"]}), grant=maria, audit=log)
    ask("Profit?", full.session(), Scripted({"sql": None, "reason": "No cost data."}), grant=maria, audit=log)
    ask("Names?", full.session(), Scripted({"sql": "SELECT name FROM customers"}, {"sql": "DROP TABLE customers"}), grant=sam, audit=log)
    ask("No user", full.session(), Scripted({"semantic": {"metrics": ["order_count"]}}), audit=log)

    entries = log.read()
    assert [e["outcome"] for e in entries] == ["governed", "verified", "sql", "asked", "declined", "failed", "governed"]
    assert [e["user"] for e in entries] == ["maria@shop.example"] * 5 + ["sam@shop.example", None]
    assert [e["role"] for e in entries][4:] == ["regional_manager", "support_agent", None]
    assert [e["row_count"] for e in entries] == [2, 3, 1, 0, 0, 0, 1]
    assert entries[2]["origin"] == "test" and entries[0]["origin"] == "app" and entries[0]["database"] == "DuckDB"
    assert entries[0]["request"] == {"metrics": ["revenue"], "dimensions": ["country"]}
    assert "customers.country IN ('Germany', 'France')" in entries[2]["executed_sql"] and entries[6]["executed_sql"] is None
    assert entries[5]["rejections"] == ["free-form SQL is not available to this user"] * 2
    assert all(e["duration_ms"] >= 0 and e["question"] for e in entries) and log.verify()["ok"]


def test_result_rows_are_never_written(full, log):
    answer = ask(
        "Who are the customers?",
        full.session(),
        Scripted({"sql": "SELECT name, country FROM customers ORDER BY customer_id LIMIT 5"}),
        audit=log,
    )
    text = log.path.read_text()
    assert answer.rows[0][0] == "Customer 0001" and len(answer.rows) == 5
    for row in answer.rows:
        assert row[0] not in text
    assert set(json.loads(text)) == {
        "at", "user", "role", "origin", "database", "question", "outcome", "request", "sql", "executed_sql",
        "row_count", "truncated", "attempts", "rejections", "duration_ms", "prev", "hash",
    }


def test_an_answer_that_cannot_be_logged_is_withheld(full, tmp_path):
    blocked = tmp_path / "is_a_directory.jsonl"
    blocked.mkdir()
    answer = ask("Orders?", full.session(), Scripted({"sql": "SELECT COUNT(*) AS n FROM orders"}), audit=AuditLog(blocked))
    assert not answer.answered and answer.rows == [] and "withheld" in answer.summary and answer.error


def test_open_audit_uses_the_configured_path(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "elsewhere.jsonl"))
    open_audit().record(question="q")
    assert (tmp_path / "elsewhere.jsonl").exists()


# --- the MCP server ------------------------------------------------------------------------------------

def test_mcp_acts_as_the_configured_user_and_logs_every_query(monkeypatch):
    import mcp_server

    def as_user(user):
        if user is None:
            monkeypatch.delenv("ASKDB_USER", raising=False)
        else:
            monkeypatch.setenv("ASKDB_USER", user)

    as_user(None)  # the sample policy's default user: full access
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM customers")["rows"] == [["2000"]]

    as_user("maria@shop.example")
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM customers")["rows"] == [["329"]]
    by_country = mcp_server.query_metrics(["customer_count"], dimensions=["country"])
    assert sorted(r[0] for r in by_country["rows"]) == ["France", "Germany"] and "WHERE customers.country IN" in by_country["sql"]
    assert "Table customers (329 rows)" in mcp_server.get_schema()
    lapsed = mcp_server.run_verified_query("lapsed_customers", {"days": 90})
    assert sum(int(r[1]) for r in lapsed["rows"]) < 182 and lapsed["verified"].startswith("reviewed by")

    as_user("sam@shop.example")
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM customers") == {"error": "Access denied: free-form SQL is not available to this user"}
    assert "unknown metric 'revenue'" in mcp_server.query_metrics(["revenue"])["error"]
    assert "- revenue:" not in mcp_server.get_catalog() and "revenue_concentration" not in mcp_server.list_verified_queries()
    assert "unit_price" not in mcp_server.get_schema()
    assert "rejected" in mcp_server.run_verified_query("revenue_concentration", {"top_percent": 10})["error"]
    assert mcp_server.query_metrics(["order_count"])["rows"] == [["20000"]]

    as_user("mallory@evil.example")
    for result in (
        mcp_server.run_query("SELECT 1"),
        mcp_server.query_metrics(["order_count"]),
        mcp_server.run_verified_query("lapsed_customers", {"days": 90}),
    ):
        assert result == {"error": "Access denied: unknown user 'mallory@evil.example'"}
    for text in (mcp_server.get_catalog(), mcp_server.get_schema(), mcp_server.list_verified_queries()):
        assert text == "Access denied: unknown user 'mallory@evil.example'"

    log = open_audit()
    entries = log.read(50)
    assert log.verify()["ok"]
    # Every data request is on record, refused or not. Reading the catalog or schema is logged only when refused.
    assert [(e["user"].split("@")[0], e["origin"][4:], e["outcome"]) for e in entries] == [
        ("ana", "run_query", "answered"),
        ("maria", "run_query", "answered"),
        ("maria", "query_metrics", "answered"),
        ("maria", "run_verified_query", "answered"),
        ("sam", "run_query", "denied"),
        ("sam", "query_metrics", "failed"),
        ("sam", "run_verified_query", "failed"),
        ("sam", "query_metrics", "answered"),
        ("mallory", "run_query", "denied"),
        ("mallory", "query_metrics", "denied"),
        ("mallory", "run_verified_query", "denied"),
        ("mallory", "get_catalog", "denied"),
        ("mallory", "get_schema", "denied"),
        ("mallory", "list_verified_queries", "denied"),
    ]
    assert entries[0]["role"] == "analyst" and entries[8]["role"] is None and entries[4]["row_count"] == 0
    assert all("rows" not in e for e in entries)
