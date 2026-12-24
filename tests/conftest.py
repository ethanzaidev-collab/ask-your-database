"""Shared test setup: tests never write to the real audit log, act as a configured user or run into the rate limit."""

import os

import pytest

os.environ["ASKDB_RATE_LIMIT"] = "off"  # before mcp_server is imported; the tests of the limit set their own


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("ASKDB_RATE_LIMIT", "off")
    monkeypatch.delenv("ASKDB_USER", raising=False)
    monkeypatch.delenv("ACCESS_POLICY", raising=False)
