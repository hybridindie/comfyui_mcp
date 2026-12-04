"""Structured audit logging for all MCP tool invocations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_serializer

_logger = logging.getLogger(__name__)

_RECORD_VERSION = 1
_TAIL_CHUNK_SIZE = 64 * 1024

# Upper bound on how far back _read_last_record may scan looking for the tail
# record. A log whose only tail is corrupt or absent beyond this window is
# treated like an empty log so appending stays O(1) instead of walking an
# arbitrarily large malformed file.
_MAX_TAIL_SCAN_BYTES = 1024 * 1024

# Bounded read helper defaults. read_records is the supported path for other
# tools (e.g. the policy decision listing), so it must never load an unbounded
# audit log into memory.
_DEFAULT_READ_LIMIT = 1000
_MAX_READ_LIMIT = 10_000

_SENSITIVE_PATTERNS = frozenset(
    {
        "token",
        "password",
        "secret",
        "api_key",
        "authorization",
        "access_token",
        "refresh_token",
        "credential",
        "private_key",
        "bearer",
        "session_id",
    }
)


def _is_sensitive_key(key: str) -> bool:
    """Check if a key name matches any sensitive pattern."""
    lower = key.lower()
    return any(p in lower for p in _SENSITIVE_PATTERNS)


def _redact_sensitive(data: dict[str, object]) -> dict[str, object]:
    """Remove sensitive keys from a dictionary, recursively including lists."""
    result: dict[str, object] = {}
    for k, v in data.items():
        if _is_sensitive_key(k):
            continue
        if isinstance(v, dict):
            result[k] = _redact_sensitive(v)
        elif isinstance(v, list):
            result[k] = [_redact_sensitive(item) if isinstance(item, dict) else item for item in v]
        else:
            result[k] = v
    return result


def canonical_record_json(record: dict[str, Any]) -> str:
    """Return the canonical JSON used to hash a record.

    The record's own ``hash`` field is excluded: it is the value being
    computed, not part of the hashed payload. Keys are sorted and separators
    are fixed so the same record always produces the same bytes.
    """
    payload = {k: v for k, v in record.items() if k != "hash"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_record_hash(record: dict[str, Any]) -> str:
    """Compute the SHA-256 of a record's canonical payload (excluding ``hash``)."""
    return hashlib.sha256(canonical_record_json(record).encode("utf-8")).hexdigest()


class AuditRecord(BaseModel):
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    tool: str
    action: str
    identity: str = ""
    prompt_id: str = ""
    nodes_used: list[str] = []
    warnings: list[str] = []
    duration_ms: int = 0
    status: str = ""
    extra: dict[str, object] = {}

    # Hash-chain metadata. Zero/empty values mean the record is legacy (written
    # before chaining existed); the serializer omits the chain block so old
    # records keep their original shape.
    seq: int = 0
    prev_hash: str = ""
    hash: str = ""
    record_version: int = 0

    @model_serializer
    def serialize(self) -> dict[str, object]:
        data: dict[str, object] = {
            "timestamp": self.timestamp,
            "tool": self.tool,
            "action": self.action,
        }
        if self.identity:
            data["identity"] = self.identity
        if self.prompt_id:
            data["prompt_id"] = self.prompt_id
        if self.nodes_used:
            data["nodes_used"] = self.nodes_used
        if self.warnings:
            data["warnings"] = self.warnings
        if self.duration_ms:
            data["duration_ms"] = self.duration_ms
        if self.status:
            data["status"] = self.status
        if self.extra:
            data["extra"] = _redact_sensitive(self.extra)
        if self.record_version or self.seq or self.prev_hash or self.hash:
            data["seq"] = self.seq
            data["prev_hash"] = self.prev_hash
            data["record_version"] = self.record_version or _RECORD_VERSION
            if self.hash:
                data["hash"] = self.hash
        return data


def _read_last_record(path: Path) -> dict[str, Any] | None:
    """Return the last parseable record from the audit log, if any.

    Reads backwards in chunks so appending stays cheap on a large log. A
    malformed trailing line is skipped so the logger can continue from the last
    good record; the verifier still reports the malformed line. The backward
    scan is capped at ``_MAX_TAIL_SCAN_BYTES``: if no parseable record is found
    within that window the log is treated like an empty one.

    A missing file returns ``None`` (a fresh log). A real read error is raised
    as ``OSError`` so the caller can fail closed instead of silently restarting
    a chain it could not inspect.
    """
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            position = fh.tell()
            buffer = b""
            scanned = 0
            while position > 0 and scanned < _MAX_TAIL_SCAN_BYTES:
                step = min(
                    _TAIL_CHUNK_SIZE,
                    position,
                    _MAX_TAIL_SCAN_BYTES - scanned,
                )
                position -= step
                scanned += step
                fh.seek(position)
                buffer = fh.read(step) + buffer
                lines = buffer.split(b"\n")
                # Unless we reached the start of the file, the first line in
                # the buffer may be truncated — ignore it.
                candidates = lines if position == 0 else lines[1:]
                for raw in reversed(candidates):
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if isinstance(data, dict):
                        return data
    except FileNotFoundError:
        return None
    return None


def _next_chain_state(last: dict[str, Any] | None) -> tuple[int, str]:
    """Return ``(seq, prev_hash)`` for the next record.

    A legacy tail (no ``hash``) starts a fresh chain at seq 1. Otherwise the
    new record links to the tail's hash and sequence.
    """
    if isinstance(last, dict):
        last_hash = last.get("hash")
        if isinstance(last_hash, str) and last_hash:
            last_seq = last.get("seq")
            if isinstance(last_seq, int) and not isinstance(last_seq, bool) and last_seq >= 0:
                return last_seq + 1, last_hash
            return 1, last_hash
    return 1, ""


def read_records(
    path: str | Path,
    limit: int = _DEFAULT_READ_LIMIT,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Read parsed audit records, newest-last, with a bounded window.

    ``offset`` and ``limit`` apply to valid records (malformed lines are
    skipped and logged). Legacy records without chain metadata are returned
    unchanged so callers can continue to read pre-chain logs. The result is
    capped at ``_MAX_READ_LIMIT`` even when a larger limit is requested.
    """
    if limit <= 0:
        return []

    capped_limit = min(limit, _MAX_READ_LIMIT)
    skip = max(offset, 0)
    records: list[dict[str, Any]] = []
    audit_path = Path(path)

    try:
        with audit_path.open("rb") as fh:
            for line_number, raw in enumerate(fh, start=1):
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    _logger.warning(
                        "AUDIT LOG: skipping undecodable line %d in %s",
                        line_number,
                        audit_path,
                    )
                    continue
                line = text.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    _logger.warning(
                        "AUDIT LOG: skipping malformed line %d in %s",
                        line_number,
                        audit_path,
                    )
                    continue
                if not isinstance(parsed, dict):
                    _logger.warning(
                        "AUDIT LOG: skipping non-object line %d in %s",
                        line_number,
                        audit_path,
                    )
                    continue
                if skip:
                    skip -= 1
                    continue
                records.append(parsed)
                if len(records) >= capped_limit:
                    break
    except FileNotFoundError:
        return []
    except OSError as e:
        _logger.warning("AUDIT LOG: cannot read records: %s", e)
        return []

    return records


class AuditLogger:
    def __init__(
        self,
        audit_file: Path,
        *,
        max_bytes: int = 10 * 1024 * 1024,
        backup_count: int = 5,
    ) -> None:
        """Create a JSONL audit logger.

        ``max_bytes`` caps the live file; crossing it rotates to
        ``audit.log.1`` … ``audit.log.N`` (``backup_count`` files). ``0``
        disables rotation; ``backup_count=0`` truncates instead of keeping
        history.
        """
        self._audit_file = Path(audit_file)
        self._max_bytes = max_bytes
        self._backup_count = backup_count
        self._dir_created = False
        self._lock = threading.Lock()

    def _is_path_safe(self) -> bool:
        """Check that neither the audit file nor any parent is a symlink.

        Uses is_symlink() which detects both live and dangling symlinks
        (unlike exists() which returns False for dangling symlinks).
        """
        if self._audit_file.is_symlink():
            return False
        return all(not parent.is_symlink() for parent in self._audit_file.parents)

    def _ensure_dir(self) -> bool:
        """Create parent directories once. Returns False on failure."""
        if self._dir_created:
            return True
        try:
            self._audit_file.parent.mkdir(parents=True, exist_ok=True)
            self._dir_created = True
            return True
        except OSError as e:
            _logger.error("AUDIT LOG FAILURE: cannot create directory: %s", e)
            return False

    def _rotate(self) -> None:
        """Rotate the live file. Caller holds the lock.

        Refuses when any backup path is a symlink, so a planted link cannot
        redirect the rotation outside the audit directory. A failed rotation
        is logged and the record is still appended (never drop audit data).
        """
        if self._backup_count <= 0:
            try:
                self._audit_file.unlink(missing_ok=True)
            except OSError as e:
                _logger.error("AUDIT LOG ROTATION FAILURE: %s", e)
            return

        backups = [
            self._audit_file.with_name(f"{self._audit_file.name}.{i}")
            for i in range(1, self._backup_count + 1)
        ]
        if any(path.is_symlink() for path in backups):
            _logger.error("AUDIT LOG ROTATION REFUSED: backup path contains symlink")
            return
        try:
            backups[-1].unlink(missing_ok=True)
            for index in range(len(backups) - 1, 0, -1):
                if backups[index - 1].exists():
                    backups[index - 1].replace(backups[index])
            self._audit_file.replace(backups[0])
        except OSError as e:
            _logger.error("AUDIT LOG ROTATION FAILURE: %s", e)

    def _write_record(self, record: AuditRecord) -> None:
        """Synchronous, thread-safe write of a single audit record."""
        with self._lock:
            # Check symlink safety on every write (not cached) to detect
            # post-init symlink swaps on the file or any parent directory
            if not self._is_path_safe():
                _logger.error(
                    "AUDIT LOG REFUSED: path contains symlink: %s",
                    self._audit_file,
                )
                return
            if not self._ensure_dir():
                return
            try:
                last = _read_last_record(self._audit_file)
            except OSError as e:
                # The previous record could not be inspected. Appending here
                # would start a new chain from scratch, silently orphaning the
                # existing one, so fail closed and drop this record instead.
                _logger.error(
                    "AUDIT LOG FAILURE: cannot read previous record; "
                    "refusing to append a fresh chain: %s",
                    e,
                )
                return
            seq, prev_hash = _next_chain_state(last)
            record.seq = seq
            record.prev_hash = prev_hash
            record.record_version = _RECORD_VERSION
            record.hash = ""

            # Hash the exact redacted JSON payload that will be written, minus
            # the hash itself. model_dump_json() applies the record serializer,
            # which redacts sensitive keys in ``extra`` before hashing.
            payload = json.loads(record.model_dump_json())
            record.hash = compute_record_hash(payload)

            data = (record.model_dump_json() + "\n").encode()
            if self._max_bytes > 0:
                try:
                    current_size = self._audit_file.stat().st_size
                except FileNotFoundError:
                    current_size = 0
                if current_size and current_size + len(data) > self._max_bytes:
                    self._rotate()
            try:
                flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
                flags |= getattr(os, "O_NOFOLLOW", 0)
                fd = os.open(str(self._audit_file), flags, 0o600)
                try:
                    view = memoryview(data)
                    while view:
                        written = os.write(fd, view)
                        if written <= 0:
                            raise OSError("Failed to write audit log record")
                        view = view[written:]
                finally:
                    os.close(fd)
            except OSError as e:
                _logger.error("AUDIT LOG FAILURE: %s", e)

    def log(self, *, tool: str, action: str, **kwargs: Any) -> AuditRecord:
        """Write an audit record as a JSON line (synchronous)."""
        record = AuditRecord(tool=tool, action=action, **kwargs)
        self._write_record(record)
        return record

    async def async_log(self, *, tool: str, action: str, **kwargs: Any) -> AuditRecord:
        """Write an audit record without blocking the event loop."""
        record = AuditRecord(tool=tool, action=action, **kwargs)
        await asyncio.to_thread(self._write_record, record)
        return record
