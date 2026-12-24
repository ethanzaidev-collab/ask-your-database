"""Audit log: one JSON line per question, chained by hash.

Each line stores who asked, what was asked, which path answered, the SQL as it
was executed and how many rows came back. Result rows are never stored. Every
line carries the hash of the line before it, so an edited or deleted line breaks
the chain and `verify` reports where.

    python -m askdb.audit logs/audit.jsonl      # check a log file

This makes tampering evident, not impossible: someone who can rewrite the whole
file can rebuild the chain, and a cut-off tail leaves a valid shorter chain. To
catch those too, copy the latest hash to a system the writer cannot change.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

try:  # advisory lock between processes; not available on Windows
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

GENESIS = "0" * 64
DEFAULT_LOG = Path(__file__).resolve().parent.parent / "logs" / "audit.jsonl"
_MAX_TEXT = 4000  # longer strings are cut, so one line always fits in the tail read below
_TAIL = 262_144


def _trim(value: Any) -> Any:
    if isinstance(value, str):
        value = value.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate cannot be written or hashed
        return value if len(value) <= _MAX_TEXT else value[:_MAX_TEXT] + "...[cut]"
    if isinstance(value, dict):
        return {str(_trim(str(k)))[:200]: _trim(v) for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_trim(v) for v in list(value)[:50]]
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return str(value)  # NaN and infinity are not valid JSON
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _trim(str(value))


def _digest(prev: str, body: dict[str, Any]) -> str:
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((prev + text).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path | str = DEFAULT_LOG) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, **fields: Any) -> dict[str, Any]:
        """Append one entry. Raises OSError if it cannot be written; callers must not answer unlogged."""
        body = {"at": datetime.now(UTC).isoformat(timespec="milliseconds"), **_trim(fields)}
        body = json.loads(json.dumps(body, allow_nan=False, default=str))  # plain JSON values only
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a+b") as handle:
                if fcntl is not None:
                    fcntl.flock(handle, fcntl.LOCK_EX)
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - _TAIL))
                tail = handle.read().decode("utf-8", errors="replace").splitlines()
                prev = GENESIS
                if tail:
                    try:
                        prev = str(json.loads(tail[-1])["hash"])
                    except (ValueError, KeyError, TypeError):
                        # A damaged last line: chain on its bytes, so the damage stays visible to verify().
                        prev = hashlib.sha256(tail[-1].encode("utf-8")).hexdigest()
                entry = {**body, "prev": prev, "hash": _digest(prev, body)}
                line = json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n"
                handle.seek(0, os.SEEK_END)
                handle.write(line.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
        return entry

    def read(self, last: int = 20) -> list[dict[str, Any]]:
        """The most recent entries, oldest first. Lines that are not valid JSON are skipped."""
        if not self.path.exists():
            return []
        entries = []
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-last:]:
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
        return entries

    def verify(self) -> dict[str, Any]:
        """Recompute the chain. Returns {"ok", "entries", "problem"}; problem names the first bad line."""
        if not self.path.exists():
            return {"ok": True, "entries": 0, "problem": None}
        prev, count = GENESIS, 0
        for number, line in enumerate(self.path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            try:
                entry = json.loads(line)
                body = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
                stored_prev, stored_hash = entry["prev"], entry["hash"]
            except (ValueError, KeyError, TypeError, AttributeError):
                return {"ok": False, "entries": count, "problem": f"line {number} is not a valid entry"}
            if stored_prev != prev:
                return {"ok": False, "entries": count, "problem": f"line {number} does not follow the line before it"}
            if stored_hash != _digest(prev, body):
                return {"ok": False, "entries": count, "problem": f"line {number} was changed after it was written"}
            prev, count = stored_hash, count + 1
        return {"ok": True, "entries": count, "problem": None}


def open_audit() -> AuditLog:
    """The log named by AUDIT_LOG, or logs/audit.jsonl."""
    return AuditLog(os.environ.get("AUDIT_LOG") or DEFAULT_LOG)


if __name__ == "__main__":
    result = AuditLog(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_LOG).verify()
    print(f"{result['entries']} entries verified" if result["ok"] else f"BROKEN: {result['problem']}")
    raise SystemExit(0 if result["ok"] else 1)
