#!/usr/bin/env python3
"""Verify the hash chain of a comfyui_mcp audit log.

Usage:
    uv run python scripts/verify_audit.py [path]

Reads the JSONL audit log, recomputes each record's SHA-256, and checks that
every ``prev_hash`` links to the record before it. It never rewrites the log.

Exit codes:
    0  chain valid (or only a legacy prefix, which has nothing to verify)
    1  first broken record found (line number and reason are printed)
    2  the log could not be read
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from comfyui_mcp.audit import compute_record_hash

_DEFAULT_AUDIT_FILE = "~/.comfyui-mcp/audit.log"


@dataclass(frozen=True)
class ChainProblem:
    """The first broken record: 1-based line number and an operator reason."""

    line: int
    reason: str


def _is_chained(record: dict[str, Any]) -> bool:
    """A record is part of a hash chain if it carries any chain metadata."""
    return any(key in record for key in ("hash", "prev_hash", "seq"))


def verify_chain(path: str | Path) -> list[ChainProblem]:
    """Return the first chain problem, or an empty list when the log is valid.

    Legacy records (no ``hash``/``prev_hash``/``seq``) are an acceptable prefix;
    they are the start of the pre-chain log. Once chained records begin, the
    chain must start at seq 1 with an empty ``prev_hash`` and every following
    record must link to its predecessor and carry a matching hash.
    """
    problems: list[ChainProblem] = []
    expected_prev_hash: str | None = None
    expected_seq: int | None = None
    seen_chained = False

    try:
        with Path(path).open("rb") as fh:
            for line_number, raw in enumerate(fh, start=1):
                try:
                    line = raw.decode("utf-8").strip()
                except UnicodeDecodeError as e:
                    # Invalid UTF-8 means the file itself is unreadable, not
                    # that the hash chain is broken: report it as a read
                    # failure (exit 2) rather than a chain problem (exit 1).
                    raise OSError(f"invalid UTF-8 at line {line_number}") from e
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    return [ChainProblem(line_number, "malformed JSON record")]
                if not isinstance(record, dict):
                    return [ChainProblem(line_number, "record is not a JSON object")]

                if not _is_chained(record):
                    if seen_chained:
                        return [
                            ChainProblem(
                                line_number,
                                "legacy record after hash-chained records (out of order write)",
                            )
                        ]
                    # Legacy prefix: nothing to verify, and the first chained
                    # record after it starts a fresh chain.
                    expected_prev_hash = None
                    expected_seq = None
                    continue

                seen_chained = True

                stored_hash = record.get("hash")
                if not isinstance(stored_hash, str) or not stored_hash:
                    return [ChainProblem(line_number, "missing hash on hash-chained record")]

                prev_hash = record.get("prev_hash", "")
                if not isinstance(prev_hash, str):
                    return [ChainProblem(line_number, "prev_hash is not a string")]

                seq = record.get("seq")
                if isinstance(seq, bool) or not isinstance(seq, int):
                    return [ChainProblem(line_number, "missing or invalid seq")]

                if prev_hash == "":
                    if seq != 1:
                        return [
                            ChainProblem(
                                line_number,
                                f"chain starts at seq {seq}, expected 1",
                            )
                        ]
                    if expected_prev_hash is not None:
                        return [
                            ChainProblem(
                                line_number,
                                "unexpected chain restart at seq 1 (records missing or reordered)",
                            )
                        ]
                else:
                    if expected_prev_hash is None:
                        return [
                            ChainProblem(
                                line_number,
                                "missing predecessor: chain starts with a non-empty prev_hash "
                                "(record deleted?)",
                            )
                        ]
                    if prev_hash != expected_prev_hash:
                        return [
                            ChainProblem(
                                line_number,
                                "prev_hash mismatch: record deleted or predecessor modified",
                            )
                        ]
                    if expected_seq is not None and seq != expected_seq + 1:
                        return [
                            ChainProblem(
                                line_number,
                                f"sequence gap: expected seq {expected_seq + 1}, got {seq} "
                                "(record deleted or reordered)",
                            )
                        ]

                computed = compute_record_hash(record)
                if computed != stored_hash:
                    return [
                        ChainProblem(
                            line_number,
                            "hash mismatch: record content was modified",
                        )
                    ]

                expected_prev_hash = stored_hash
                expected_seq = seq
    except FileNotFoundError:
        raise
    except OSError:
        raise

    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a comfyui_mcp audit log hash chain.")
    parser.add_argument(
        "path",
        nargs="?",
        default=os.environ.get("COMFYUI_AUDIT_FILE", _DEFAULT_AUDIT_FILE),
        help=f"audit log path (default: {_DEFAULT_AUDIT_FILE})",
    )
    args = parser.parse_args(argv)
    audit_path = Path(args.path).expanduser()

    try:
        problems = verify_chain(audit_path)
    except FileNotFoundError:
        print(f"error: audit log not found: {audit_path}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"error: cannot read audit log {audit_path}: {e}", file=sys.stderr)
        return 2

    if problems:
        problem = problems[0]
        print(f"INVALID: line {problem.line}: {problem.reason}")
        return 1

    print(f"VALID: audit chain valid: {audit_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
