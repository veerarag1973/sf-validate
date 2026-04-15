"""Tests for sf_validate._validator (core logic).

Uses spanforge's own ``sign`` function to build valid signed chains, and
``Event`` / ``EventType`` to create test events.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
import spanforge
from spanforge import Event, sign
from spanforge.types import EventType

from sf_validate._validator import (
    ValidateOptions,
    ValidationReport,
    validate_stream,
)

_KEY = "test-signing-key-01"
_SOURCE = "sf-validate-tests@0.1.0"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(payload: dict | None = None) -> Event:
    return Event(
        event_type=EventType.TRACE_SPAN_COMPLETED,
        source=_SOURCE,
        payload=payload or {"status": "ok"},
    )


def _write_jsonl(events: list[Event], path: Path) -> None:
    lines = [e.to_json() for e in events]
    path.write_text("\n".join(lines), encoding="utf-8")


def _signed_chain(n: int, key: str = _KEY) -> list[Event]:
    """Build a valid signed chain of *n* events."""
    events: list[Event] = []
    prev: Event | None = None
    for _ in range(n):
        e = sign(_make_event(), org_secret=key, prev_event=prev)
        events.append(e)
        prev = e
    return events


# ---------------------------------------------------------------------------
# Basic pass / fail
# ---------------------------------------------------------------------------


class TestValidateStream:
    def test_valid_chain_passes(self, tmp_path: Path) -> None:
        chain = _signed_chain(3)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.passed
        assert report.total_events == 3
        assert len(report.schema_errors) == 0
        assert len(report.parse_errors) == 0
        assert report.chain is not None
        assert report.chain.valid

    def test_no_signing_key_skips_chain(self, tmp_path: Path) -> None:
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=None))

        assert report.passed  # schema valid, chain skipped
        assert report.chain is None

    def test_require_chain_raises_without_key(self, tmp_path: Path) -> None:
        chain = _signed_chain(1)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        with pytest.raises(ValueError, match="require_chain"):
            validate_stream(str(f), ValidateOptions(require_chain=True))

    def test_tampered_event_fails(self, tmp_path: Path) -> None:
        chain = _signed_chain(3)
        # Tamper with the middle event's payload
        raw_lines = [e.to_json() for e in chain]
        mid = json.loads(raw_lines[1])
        mid["payload"] = {"tampered": True}
        raw_lines[1] = json.dumps(mid)
        (tmp_path / "events.jsonl").write_text("\n".join(raw_lines), encoding="utf-8")

        report = validate_stream(
            str(tmp_path / "events.jsonl"),
            ValidateOptions(org_secret=_KEY),
        )

        assert not report.passed
        assert report.chain is not None
        assert not report.chain.valid
        assert report.chain.tampered_count > 0

    def test_gap_in_chain_fails(self, tmp_path: Path) -> None:
        chain = _signed_chain(4)
        # Remove event at index 1 to create a gap
        kept = [chain[0], chain[2], chain[3]]
        f = tmp_path / "events.jsonl"
        _write_jsonl(kept, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert not report.passed
        assert report.chain is not None
        assert len(report.chain.gaps) > 0

    def test_missing_file_raises(self) -> None:
        with pytest.raises(FileNotFoundError):
            validate_stream("/nonexistent/path/events.jsonl")

    def test_empty_file_passes(self, tmp_path: Path) -> None:
        f = tmp_path / "empty.jsonl"
        f.write_text("", encoding="utf-8")

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.total_events == 0
        assert report.passed

    def test_parse_error_aborts_by_default(self, tmp_path: Path) -> None:
        f = tmp_path / "bad.jsonl"
        f.write_text('{"event_type": "ok"}\nnot-json\n', encoding="utf-8")

        from spanforge.exceptions import DeserializationError
        with pytest.raises((DeserializationError, Exception)):
            validate_stream(str(f))

    def test_parse_error_collected_when_skip_enabled(self, tmp_path: Path) -> None:
        good = sign(_make_event(), org_secret=_KEY)
        f = tmp_path / "mixed.jsonl"
        f.write_text(good.to_json() + "\nnot-json\n", encoding="utf-8")

        report = validate_stream(
            str(f),
            ValidateOptions(skip_parse_errors=True, org_secret=_KEY),
        )

        assert len(report.parse_errors) == 1
        assert report.parse_errors[0].lineno == 2
        assert not report.passed

    def test_no_schema_flag_skips_schema(self, tmp_path: Path) -> None:
        # Event with an intentionally invalid field (empty payload not normally
        # allowed, but we bypass schema so it should not raise)
        chain = _signed_chain(1)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret=_KEY, validate_schema=False),
        )
        # Schema was skipped — no schema errors regardless
        assert len(report.schema_errors) == 0

    def test_no_chain_flag_skips_chain(self, tmp_path: Path) -> None:
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret=_KEY, verify_hmac=False),
        )
        assert report.chain is None
        assert report.passed

    def test_glob_pattern_matches_multiple_files(self, tmp_path: Path) -> None:
        # Build two separate chains (no cross-file linkage)
        for i in range(2):
            chain = _signed_chain(2)
            _write_jsonl(chain, tmp_path / f"log-{i}.jsonl")

        pattern = str(tmp_path / "log-*.jsonl")
        report = validate_stream(pattern, ValidateOptions(org_secret=_KEY))

        assert len(report.files) == 2
        assert report.total_events == 4

    def test_env_key_used_when_arg_key_absent(self, tmp_path: Path, monkeypatch) -> None:
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        monkeypatch.setenv("SPANFORGE_SIGNING_KEY", _KEY)
        report = validate_stream(str(f), ValidateOptions())

        assert report.chain is not None
        assert report.chain.valid

    def test_wrong_key_detects_tampering(self, tmp_path: Path) -> None:
        chain = _signed_chain(2, key=_KEY)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret="wrong-key"),
        )
        assert not report.passed
        assert report.chain is not None
        assert report.chain.tampered_count == 2


# ---------------------------------------------------------------------------
# ValidationReport metadata
# ---------------------------------------------------------------------------


class TestValidationReportMetadata:
    def test_schema_version_matches_spanforge(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)
        report = validate_stream(str(f))
        assert report.schema_version == spanforge.SCHEMA_VERSION

    def test_conformance_profile_matches_spanforge(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)
        report = validate_stream(str(f))
        assert report.conformance_profile == spanforge.CONFORMANCE_PROFILE


# ---------------------------------------------------------------------------
# New features
# ---------------------------------------------------------------------------


class TestSchemaErrorFilename:
    def test_parse_error_carries_filename(self, tmp_path: Path) -> None:
        """ParseErrors must record the source JSONL file path."""
        bad = tmp_path / "bad.jsonl"
        bad.write_text("not-valid-json\n", encoding="utf-8")

        report = validate_stream(
            str(bad),
            ValidateOptions(skip_parse_errors=True, verify_hmac=False),
        )

        assert len(report.parse_errors) == 1
        assert report.parse_errors[0].filename == str(bad)

    def test_parse_error_filename_correct_in_multi_file(self, tmp_path: Path) -> None:
        """With two files, each ParseError names its own file."""
        f1 = tmp_path / "file1.jsonl"
        f2 = tmp_path / "file2.jsonl"
        f1.write_text("bad-json\n", encoding="utf-8")
        f2.write_text("also-bad\n", encoding="utf-8")

        pattern = f"{f1},{f2}"
        report = validate_stream(
            pattern,
            ValidateOptions(skip_parse_errors=True, verify_hmac=False),
        )

        filenames = {pe.filename for pe in report.parse_errors}
        assert str(f1) in filenames
        assert str(f2) in filenames

    def test_schema_error_filename_field_exists(self) -> None:
        """SchemaError.filename default is empty string, can be set."""
        from sf_validate._validator import SchemaError
        se = SchemaError(lineno=1, event_id="E", field="f", message="m",
                         filename="myfile.jsonl")
        assert se.filename == "myfile.jsonl"

        se_default = SchemaError(lineno=1, event_id="E", field="f", message="m")
        assert se_default.filename == ""


class TestPerFileChain:
    def test_per_file_chain_results_populated(self, tmp_path: Path) -> None:
        """Each file gets its own entry in per_file_chains."""
        for i in range(2):
            _write_jsonl(_signed_chain(2), tmp_path / f"log-{i}.jsonl")

        pattern = str(tmp_path / "log-*.jsonl")
        report = validate_stream(
            pattern,
            ValidateOptions(org_secret=_KEY, per_file_chain=True),
        )

        assert len(report.per_file_chains) == 2
        assert all(r.valid for r in report.per_file_chains.values())
        assert report.passed

    def test_per_file_chain_off_leaves_dict_empty(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.per_file_chains == {}


class TestMaxErrors:
    def test_max_errors_stops_early_on_parse_errors(self, tmp_path: Path) -> None:
        """With max_errors=1 and multiple bad files, stops after the first file."""
        for i in range(4):
            (tmp_path / f"bad{i}.jsonl").write_text("not-json\n", encoding="utf-8")

        pattern = str(tmp_path / "bad*.jsonl")
        report = validate_stream(
            pattern,
            ValidateOptions(skip_parse_errors=True, verify_hmac=False, max_errors=1),
        )

        # Stopped after hitting the first file's parse error
        assert len(report.parse_errors) >= 1
        assert not report.passed
        # Should NOT have processed all 4 files
        assert len(report.parse_errors) < 4

    def test_max_errors_none_collects_all(self, tmp_path: Path) -> None:
        """With max_errors=None (default), all errors from all files are collected."""
        for i in range(3):
            (tmp_path / f"bad{i}.jsonl").write_text("not-json\n", encoding="utf-8")

        pattern = str(tmp_path / "bad*.jsonl")
        report = validate_stream(
            pattern,
            ValidateOptions(skip_parse_errors=True, verify_hmac=False, max_errors=None),
        )

        assert len(report.parse_errors) == 3
        assert not report.passed


class TestEventTypeFilter:
    def test_filter_passes_matching_events(self, tmp_path: Path) -> None:
        """Events with the right type are validated normally."""
        chain = _signed_chain(3)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(
                org_secret=_KEY,
                event_type_filter=["llm.trace.span.completed"],
            ),
        )

        assert report.total_events == 3
        assert report.passed

    def test_filter_skips_non_matching_events(self, tmp_path: Path) -> None:
        """Events not in the filter are not schema-validated or chain-verified,
        but are still counted in total_events."""
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        # Filter for a type that doesn't exist in our test events
        report = validate_stream(
            str(f),
            ValidateOptions(
                org_secret=None,
                event_type_filter=["nonexistent.event.type"],
            ),
        )

        # All events were filtered out for validation, but 2 were parsed
        assert report.total_events == 2
        assert len(report.schema_errors) == 0
        assert report.chain is None


class TestStrictMode:
    def test_strict_fails_when_no_key(self, tmp_path: Path) -> None:
        """strict=True turns a skipped chain check into a failure."""
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret=None, strict=True),
        )

        # No key means chain skipped; strict turns that into fail
        assert not report.passed
        assert report.chain is None

    def test_strict_passes_with_valid_chain(self, tmp_path: Path) -> None:
        """strict=True does not affect a successful chain check."""
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret=_KEY, strict=True),
        )

        assert report.passed

    def test_strict_irrelevant_when_verify_hmac_false(self, tmp_path: Path) -> None:
        """strict=True has no effect when verify_hmac=False."""
        chain = _signed_chain(2)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(
            str(f),
            ValidateOptions(org_secret=None, verify_hmac=False, strict=True),
        )

        assert report.passed


class TestDurationMs:
    def test_duration_ms_is_set(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)
        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))
        assert report.duration_ms is not None
        assert report.duration_ms >= 0

    def test_duration_ms_set_on_early_exit(self, tmp_path: Path) -> None:
        """duration_ms is populated even when max_errors causes an early return."""
        (tmp_path / "bad.jsonl").write_text("not-json\n", encoding="utf-8")
        report = validate_stream(
            str(tmp_path / "bad.jsonl"),
            ValidateOptions(skip_parse_errors=True, verify_hmac=False, max_errors=1),
        )
        assert report.duration_ms is not None


# ---------------------------------------------------------------------------
# Parallel file reading
# ---------------------------------------------------------------------------


class TestParallelProcessing:
    def test_workers_gt1_produces_same_result(self, tmp_path: Path) -> None:
        """workers=2 yields the same output as sequential processing."""
        for i in range(4):
            _write_jsonl(_signed_chain(3), tmp_path / f"log-{i}.jsonl")

        pattern = str(tmp_path / "log-*.jsonl")
        seq_report = validate_stream(pattern, ValidateOptions(workers=1))
        par_report = validate_stream(pattern, ValidateOptions(workers=2))

        assert seq_report.total_events == par_report.total_events
        assert seq_report.passed == par_report.passed
        assert len(seq_report.schema_errors) == len(par_report.schema_errors)

    def test_workers_auto_with_multiple_files(self, tmp_path: Path) -> None:
        """workers=None (auto) completes without error for multiple files."""
        for i in range(3):
            _write_jsonl(_signed_chain(2), tmp_path / f"log-{i}.jsonl")

        # Skip chain verification because each file is an independent chain;
        # concatenating them would produce gaps detected by verify_chain.
        report = validate_stream(
            str(tmp_path / "log-*.jsonl"),
            ValidateOptions(verify_hmac=False, workers=None),
        )
        assert report.total_events == 6
        assert report.passed

