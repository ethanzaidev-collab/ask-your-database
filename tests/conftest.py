"""Shared test setup: tests never write to the real audit log, act as a configured user, run into the rate
limit or touch a real ChatGPT sign-in. A run also fails if the German texts have fallen behind the English ones."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ["ASKDB_RATE_LIMIT"] = "off"  # before mcp_server is imported; the tests of the limit set their own


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "off")
    monkeypatch.setenv("ASKDB_CHATGPT_HOME", str(tmp_path / "no-chatgpt-sign-in"))  # never the real sign-in
    monkeypatch.delenv("ASKDB_USER", raising=False)
    monkeypatch.delenv("ACCESS_POLICY", raising=False)


# Checked once per run and not as a test: the number of tests in the README counts tests of the program.
CHECK_GERMAN = Path(__file__).resolve().parent.parent / "scripts" / "check_german.py"
german = {}


def pytest_sessionfinish(session, exitstatus):
    done = subprocess.run([sys.executable, str(CHECK_GERMAN)], capture_output=True, text=True, encoding="utf-8")
    german["report"] = (done.stdout + done.stderr).strip()
    if done.returncode and exitstatus == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_line(german.get("report", ""))
