"""Audit log: one JSON line per question, chained by hash.

Each line stores who asked, what was asked, which path answered, the SQL as it
was executed and how many rows came back. Result rows are never stored. Every
line carries the hash of the line before it, so an edited or deleted line breaks
the chain and `verify` reports where.

    python -m askdb.audit logs/audit.jsonl                  # check the chain
    python -m askdb.audit logs/audit.jsonl --checkpoint     # print "entries:hash" for the log as it is now
    python -m askdb.audit logs/audit.jsonl --expect 120:ab…  # also check that this checkpoint is still in the log

The chain alone makes tampering evident, not impossible: someone who can rewrite
the whole file can rebuild it, and a cut-off tail leaves a valid shorter chain.
A checkpoint closes that gap. Print one on a schedule and keep it where the
writer of the log cannot change it (another machine, a ticket, a mailbox);
`--expect` then fails if entries were removed from the end or the log was rewritten.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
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


def _tail_lines(handle: Any, wanted: int) -> list[bytes]:
    """The last ``wanted`` lines of an open binary file, however long they are.

    Lines end at a newline byte and nowhere else. Splitting text with str.splitlines() would also
    break at characters such as U+2028, which JSON leaves unescaped inside a string: a question
    containing one would then look like a damaged entry.
    """
    handle.seek(0, os.SEEK_END)
    size, window = handle.tell(), _TAIL
    while True:
        start = max(0, size - window)
        handle.seek(start)
        lines = handle.read(size - start).split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()  # the file ends with a newline
        if start > 0:
            lines = lines[1:]  # the first piece may be the end of a longer line
        if len(lines) >= wanted or start == 0:
            return lines[-wanted:] if wanted else []
        window *= 4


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
                last = _tail_lines(handle, 1)
                prev = GENESIS
                if last:
                    text = last[0].decode("utf-8", errors="replace")
                    try:
                        prev = str(json.loads(text)["hash"])
                    except (ValueError, KeyError, TypeError):
                        # A damaged last line: chain on its bytes, so the damage stays visible to verify().
                        prev = hashlib.sha256(text.encode("utf-8")).hexdigest()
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
        with open(self.path, "rb") as handle:
            lines = _tail_lines(handle, last)
        entries = []
        for line in lines:
            try:
                entries.append(json.loads(line.decode("utf-8", errors="replace")))
            except ValueError:
                continue
        return entries

    def verify(self, expect: str | None = None) -> dict[str, Any]:
        """Recompute the chain. Returns {"ok", "entries", "problem", "checkpoint"}.

        ``problem`` names the first bad line. ``checkpoint`` is "entries:hash of the last entry" for
        a log that is intact. ``expect`` is a checkpoint noted earlier: the log must still hold that
        entry at that position, which a log cut short or written anew does not.
        """
        wanted_count, wanted_hash = None, None
        if expect:
            number, _, wanted_hash = expect.strip().partition(":")
            if not number.isdigit() or len(wanted_hash) != 64:
                raise ValueError("a checkpoint looks like 120:<64 hex digits>")
            wanted_count = int(number)

        def broken(count: int, problem: str) -> dict[str, Any]:
            return {"ok": False, "entries": count, "problem": problem, "checkpoint": None}

        prev, count, at_checkpoint = GENESIS, 0, GENESIS if wanted_count == 0 else None
        if self.path.exists():
            with open(self.path, "rb") as handle:
                for number, raw in enumerate(handle, 1):  # a binary file yields lines ending in a newline byte only
                    try:
                        entry = json.loads(raw.rstrip(b"\n").decode("utf-8", errors="replace"))
                        body = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
                        stored_prev, stored_hash = entry["prev"], entry["hash"]
                    except (ValueError, KeyError, TypeError, AttributeError):
                        return broken(count, f"line {number} is not a valid entry")
                    if stored_prev != prev:
                        return broken(count, f"line {number} does not follow the line before it")
                    if stored_hash != _digest(prev, body):
                        return broken(count, f"line {number} was changed after it was written")
                    prev, count = stored_hash, count + 1
                    if count == wanted_count:
                        at_checkpoint = stored_hash
        if wanted_count is not None:
            if count < wanted_count:
                return broken(count, f"the log has {count} entries but the checkpoint was taken at {wanted_count}: entries are missing from the end")
            if at_checkpoint != wanted_hash:
                return broken(count, f"entry {wanted_count} is not the one the checkpoint was taken at: the log was written anew")
        return {"ok": True, "entries": count, "problem": None, "checkpoint": f"{count}:{prev}"}


def open_audit() -> AuditLog:
    """The log named by AUDIT_LOG, or logs/audit.jsonl."""
    return AuditLog(os.environ.get("AUDIT_LOG") or DEFAULT_LOG)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m askdb.audit", description="Check the audit log's hash chain.")
    parser.add_argument("path", nargs="?", default=None, help="the log file (default: AUDIT_LOG or logs/audit.jsonl)")
    parser.add_argument("--checkpoint", action="store_true", help="print entries:hash for the log as it is now")
    parser.add_argument("--expect", metavar="N:HASH", help="a checkpoint printed earlier, which the log must still contain")
    options = parser.parse_args()
    result = (AuditLog(options.path) if options.path else open_audit()).verify(options.expect)
    if not result["ok"]:
        print(f"BROKEN: {result['problem']}")
        raise SystemExit(1)
    print(result["checkpoint"] if options.checkpoint else f"{result['entries']} entries verified")
