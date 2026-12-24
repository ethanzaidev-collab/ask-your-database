"""Shared test setup: tests never write to the real audit log, act as a configured user, run into the rate
limit or touch a real ChatGPT sign-in."""

import os

import pytest

os.environ["ASKDB_RATE_LIMIT"] = "off"  # before mcp_server is imported; the tests of the limit set their own


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "off")
    monkeypatch.setenv("ASKDB_CHATGPT_HOME", str(tmp_path / "no-chatgpt-sign-in"))  # never the real sign-in
    monkeypatch.delenv("ASKDB_USER", raising=False)
    monkeypatch.delenv("ACCESS_POLICY", raising=False)
