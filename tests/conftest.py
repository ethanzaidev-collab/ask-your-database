"""Shared test setup: tests never write to the real audit log or act as a configured user."""

import pytest


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("ASKDB_USER", raising=False)
    monkeypatch.delenv("ACCESS_POLICY", raising=False)
