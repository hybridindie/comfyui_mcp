"""Tests for the hash-chained audit log and its verifier."""

import importlib.util
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

import comfyui_mcp.audit as audit_module
from comfyui_mcp.audit import (
    _MAX_TAIL_SCAN_BYTES,
    AuditLogger,
    _read_last_record,
    compute_record_hash,
    read_records,
)

_VERIFY_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_audit.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_audit", _VERIFY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify_audit = _load_verifier()


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _write_lines(path: Path, records: list[dict]) -> None:
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def _log_three(tmp_path: Path) -> tuple[Path, list[dict]]:
    path = tmp_path / "audit.log"
    logger = AuditLogger(audit_file=path)
    logger.log(tool="tool_a", action="called")
    logger.log(tool="tool_b", action="called")
    logger.log(tool="tool_c", action="called")
    return path, _lines(path)


class TestChainMetadata:
    def test_logged_records_carry_chain_fields(self, tmp_path):
        _, records = _log_three(tmp_path)
        assert [record["seq"] for record in records] == [1, 2, 3]
        assert records[0]["prev_hash"] == ""
        assert records[1]["prev_hash"] == records[0]["hash"]
        assert records[2]["prev_hash"] == records[1]["hash"]
        assert all(record["record_version"] == 1 for record in records)
        assert all(len(record["hash"]) == 64 for record in records)

    def test_record_hash_matches_canonical_payload(self, tmp_path):
        _, records = _log_three(tmp_path)

        for record in records:
            assert record["hash"] == compute_record_hash(record)

    def test_chain_continues_across_logger_instances(self, tmp_path):
        path = tmp_path / "audit.log"
        AuditLogger(audit_file=path).log(tool="first", action="called")
        AuditLogger(audit_file=path).log(tool="second", action="called")

        first, second = _lines(path)
        assert second["seq"] == 2
        assert second["prev_hash"] == first["hash"]
        assert verify_audit.verify_chain(path) == []

    def test_fresh_logger_on_existing_log_links_to_tail(self, tmp_path):
        path, records = _log_three(tmp_path)

        logger = AuditLogger(audit_file=path)
        record = logger.log(tool="tool_d", action="called")

        assert record.seq == 4
        assert record.prev_hash == records[-1]["hash"]
        assert [item["seq"] for item in _lines(path)] == [1, 2, 3, 4]

    def test_serializer_omits_chain_fields_for_legacy_shape(self):
        from comfyui_mcp.audit import AuditRecord

        data = json.loads(AuditRecord(tool="get_queue", action="called").model_dump_json())
        assert set(data) == {"timestamp", "tool", "action"}


class TestRedactionAndHashing:
    def test_sensitive_values_are_redacted_before_hashing(self, tmp_path):
        path = tmp_path / "audit.log"
        logger = AuditLogger(audit_file=path)
        logger.log(
            tool="generate_image",
            action="called",
            extra={"arguments": {"token": "super-secret-value", "prompt": "a cat"}},
        )
        logger.log(tool="generate_image", action="completed")

        content = path.read_text()
        assert "super-secret-value" not in content

        records = _lines(path)
        assert records[0]["extra"] == {"arguments": {"prompt": "a cat"}}
        assert records[0]["hash"] == compute_record_hash(records[0])
        assert verify_audit.verify_chain(path) == []

    def test_nested_sensitive_values_do_not_break_the_chain(self, tmp_path):
        path = tmp_path / "audit.log"
        logger = AuditLogger(audit_file=path)
        logger.log(
            tool="test",
            action="called",
            extra={
                "arguments": {
                    "api_key": "key-value",
                    "nested": {"password": "pw-value", "safe": "visible"},
                }
            },
        )

        content = path.read_text()
        assert "key-value" not in content
        assert "pw-value" not in content
        assert verify_audit.verify_chain(path) == []


class TestReadRecords:
    def test_returns_all_records(self, tmp_path):
        path, records = _log_three(tmp_path)

        read = read_records(path)

        assert read == records

    def test_limit_and_offset_bound_the_window(self, tmp_path):
        path, _ = _log_three(tmp_path)

        read = read_records(path, limit=1, offset=1)

        assert len(read) == 1
        assert read[0]["tool"] == "tool_b"

    def test_zero_limit_returns_empty(self, tmp_path):
        path, _ = _log_three(tmp_path)

        assert read_records(path, limit=0) == []

    def test_malformed_lines_are_skipped(self, tmp_path):
        path = tmp_path / "audit.log"
        path.write_text(
            '{"timestamp": "t", "tool": "one", "action": "called"}\n'
            "not json at all\n"
            "[1, 2, 3]\n"
            '{"timestamp": "t", "tool": "two", "action": "called"}\n'
        )

        read = read_records(path)

        assert [record["tool"] for record in read] == ["one", "two"]

    def test_invalid_utf8_lines_are_skipped(self, tmp_path, caplog):
        path = tmp_path / "audit.log"
        path.write_bytes(
            b'{"timestamp": "t", "tool": "one", "action": "called"}\n'
            b"\xff\xfe not utf-8\n"
            b'{"timestamp": "t", "tool": "two", "action": "called"}\n'
        )

        with caplog.at_level(logging.WARNING, logger="comfyui_mcp.audit"):
            read = read_records(path)

        assert [record["tool"] for record in read] == ["one", "two"]
        assert "undecodable line 2" in caplog.text

    def test_legacy_records_are_returned_unchanged(self, tmp_path):
        path = tmp_path / "audit.log"
        legacy = {"timestamp": "t", "tool": "old", "action": "called"}
        _write_lines(path, [legacy])

        assert read_records(path) == [legacy]
        assert "seq" not in read_records(path)[0]

    def test_missing_file_returns_empty(self, tmp_path):
        assert read_records(tmp_path / "does-not-exist.log") == []


class TestTailRead:
    """The logger's backward tail scan is bounded and fails closed on errors."""

    def test_corrupt_tail_links_to_last_good_record(self, tmp_path):
        path, records = _log_three(tmp_path)
        with path.open("ab") as fh:
            fh.write(b"{broken tail\n")

        logger = AuditLogger(audit_file=path)
        record = logger.log(tool="after_corruption", action="called")

        assert record.seq == 4
        assert record.prev_hash == records[-1]["hash"]

    def test_tail_scan_is_capped(self, tmp_path):
        path, _ = _log_three(tmp_path)
        with path.open("ab") as fh:
            fh.write(b"\n" * (_MAX_TAIL_SCAN_BYTES + 2))

        assert _read_last_record(path) is None

        record = AuditLogger(audit_file=path).log(tool="after_gap", action="called")
        assert record.seq == 1
        assert record.prev_hash == ""

    def test_read_failure_fails_closed(self, tmp_path, monkeypatch):
        path = tmp_path / "audit.log"
        logger = AuditLogger(audit_file=path)
        logger.log(tool="first", action="called")
        before = path.read_bytes()

        def _boom(_path):
            raise OSError("injected read failure")

        monkeypatch.setattr(audit_module, "_read_last_record", _boom)

        logger.log(tool="should_not_append", action="called")

        assert path.read_bytes() == before


class TestVerifier:
    def test_intact_chain_is_valid(self, tmp_path):
        path, _ = _log_three(tmp_path)

        assert verify_audit.verify_chain(path) == []
        assert verify_audit.main([str(path)]) == 0

    def test_edited_content_reports_first_broken_line(self, tmp_path, capsys):
        path, records = _log_three(tmp_path)
        records[1]["tool"] = "tampered"
        _write_lines(path, records)

        problems = verify_audit.verify_chain(path)

        assert problems[0].line == 2
        assert "hash mismatch" in problems[0].reason
        assert verify_audit.main([str(path)]) == 1
        output = capsys.readouterr().out
        assert "line 2" in output
        assert "hash mismatch" in output

    def test_edited_prev_hash_is_detected(self, tmp_path):
        path, records = _log_three(tmp_path)
        records[1]["prev_hash"] = "0" * 64
        _write_lines(path, records)

        problems = verify_audit.verify_chain(path)

        assert problems[0].line == 2
        assert "prev_hash mismatch" in problems[0].reason

    def test_deleted_record_is_detected(self, tmp_path):
        path, records = _log_three(tmp_path)
        _write_lines(path, [records[0], records[2]])

        problems = verify_audit.verify_chain(path)

        assert problems[0].line == 2
        assert "prev_hash mismatch" in problems[0].reason
        assert "deleted" in problems[0].reason

    def test_deleted_first_record_is_detected(self, tmp_path):
        path, records = _log_three(tmp_path)
        _write_lines(path, records[1:])

        problems = verify_audit.verify_chain(path)

        assert problems[0].line == 1
        assert "missing predecessor" in problems[0].reason

    def test_legacy_prefix_is_not_rejected(self, tmp_path):
        path = tmp_path / "audit.log"
        path.write_text(
            '{"timestamp": "t", "tool": "legacy_one", "action": "called"}\n'
            '{"timestamp": "t", "tool": "legacy_two", "action": "called"}\n'
        )
        logger = AuditLogger(audit_file=path)
        logger.log(tool="new_one", action="called")
        logger.log(tool="new_two", action="called")

        records = _lines(path)
        assert records[2]["seq"] == 1
        assert records[2]["prev_hash"] == ""
        assert verify_audit.verify_chain(path) == []

    def test_legacy_only_log_is_valid(self, tmp_path):
        path = tmp_path / "audit.log"
        _write_lines(
            path,
            [
                {"timestamp": "t", "tool": "old_one", "action": "called"},
                {"timestamp": "t", "tool": "old_two", "action": "called"},
            ],
        )

        assert verify_audit.verify_chain(path) == []

    def test_malformed_json_reports_line(self, tmp_path):
        path = tmp_path / "audit.log"
        path.write_text('{"timestamp": "t", "tool": "one", "action": "called"}\nnot-json\n')

        problems = verify_audit.verify_chain(path)

        assert problems[0].line == 2
        assert "malformed JSON" in problems[0].reason

    def test_invalid_utf8_is_unreadable_not_a_chain_break(self, tmp_path):
        path = tmp_path / "audit.log"
        path.write_bytes(
            b'{"timestamp": "t", "tool": "one", "action": "called"}\n\xff\xfe not utf-8\n'
        )

        with pytest.raises(OSError, match="invalid UTF-8"):
            verify_audit.verify_chain(path)
        assert verify_audit.main([str(path)]) == 2

    def test_missing_file_exits_two(self, tmp_path):
        assert verify_audit.main([str(tmp_path / "missing.log")]) == 2

    def test_cli_exit_codes(self, tmp_path):
        path, records = _log_three(tmp_path)

        valid = subprocess.run(  # noqa: S603 - fixed local script, no user input
            [sys.executable, str(_VERIFY_SCRIPT), str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert valid.returncode == 0
        assert "VALID" in valid.stdout

        records[0]["tool"] = "tampered"
        _write_lines(path, records)
        invalid = subprocess.run(  # noqa: S603 - fixed local script, no user input
            [sys.executable, str(_VERIFY_SCRIPT), str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert invalid.returncode == 1
        assert "line 1" in invalid.stdout


@pytest.mark.parametrize("limit", [1, 2, 10])
def test_read_records_limit_never_exceeds_rows(tmp_path, limit):
    path, _ = _log_three(tmp_path)
    assert len(read_records(path, limit=limit)) == min(limit, 3)
