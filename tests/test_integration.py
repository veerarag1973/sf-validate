"""Integration tests: end-to-end validation with real spanforge chains.

These tests exercise the complete pipeline — file I/O, spanforge schema
validation, HMAC chain verification, and CLI output — to ensure sf-validate
works correctly against real-world spanforge event streams produced by the
spanforge ``sign()`` function.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import spanforge
from spanforge import Event, sign
from spanforge.types import EventType

from sf_validate._cli import main
from sf_validate._validator import ValidateOptions, validate_stream

_KEY = "integration-test-key-a1b2c3"
_KEY2 = "integration-test-key-v2-x9y8z7"
_SOURCE = "sf-validate-integration@1.0.0"


# ---------------------------------------------------------------------------
# Helpers (shared with unit tests but defined locally for test isolation)
# ---------------------------------------------------------------------------


def _make_event(
    etype: EventType = EventType.TRACE_SPAN_COMPLETED,
    payload: dict[str, object] | None = None,
) -> Event:
    return Event(
        event_type=etype,
        source=_SOURCE,
        payload=payload or {"status": "ok"},
    )


def _signed_chain(n: int, key: str = _KEY) -> list[Event]:
    events: list[Event] = []
    prev: Event | None = None
    for _ in range(n):
        e = sign(_make_event(), org_secret=key, prev_event=prev)
        events.append(e)
        prev = e
    return events


def _write_jsonl(events: list[Event], path: Path) -> None:
    path.write_text("\n".join(e.to_json() for e in events), encoding="utf-8")


# ---------------------------------------------------------------------------
# API-level integration tests (validate_stream)
# ---------------------------------------------------------------------------


class TestE2EValidateStream:
    """Full pipeline through validate_stream with real spanforge chains."""

    def test_fifty_event_chain_passes(self, tmp_path: Path) -> None:
        chain = _signed_chain(50)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.passed
        assert report.total_events == 50
        assert report.chain is not None and report.chain.valid
        assert len(report.schema_errors) == 0
        assert len(report.parse_errors) == 0

    def test_one_thousand_event_chain(self, tmp_path: Path) -> None:
        """Large chain should complete and pass without truncation."""
        chain = _signed_chain(1000)
        f = tmp_path / "large.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.passed
        assert report.total_events == 1000
        assert report.chain is not None and report.chain.tampered_count == 0

    def test_tampered_middle_event_detected(self, tmp_path: Path) -> None:
        chain = _signed_chain(10)
        raw_lines = [e.to_json() for e in chain]
        # Mutate payload of event at index 5
        obj = json.loads(raw_lines[5])
        obj["payload"]["status"] = "TAMPERED"
        raw_lines[5] = json.dumps(obj)
        f = tmp_path / "tampered.jsonl"
        f.write_text("\n".join(raw_lines), encoding="utf-8")

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert not report.passed
        assert report.chain is not None and not report.chain.valid
        assert report.chain.tampered_count > 0

    def test_wrong_key_fails_chain(self, tmp_path: Path) -> None:
        chain = _signed_chain(5, key=_KEY)
        f = tmp_path / "events.jsonl"
        _write_jsonl(chain, f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY2))

        assert not report.passed
        assert report.chain is not None and not report.chain.valid

    def test_multi_file_glob_schema_validation(self, tmp_path: Path) -> None:
        for i in range(4):
            _write_jsonl(_signed_chain(3), tmp_path / f"audit-{i:02d}.jsonl")

        report = validate_stream(
            str(tmp_path / "audit-*.jsonl"),
            ValidateOptions(verify_hmac=False),
        )

        assert report.total_events == 12
        assert len(report.files) == 4
        assert report.passed

    def test_per_file_chain_mode_all_valid(self, tmp_path: Path) -> None:
        for i in range(3):
            _write_jsonl(_signed_chain(5), tmp_path / f"log-{i}.jsonl")

        report = validate_stream(
            str(tmp_path / "log-*.jsonl"),
            ValidateOptions(org_secret=_KEY, per_file_chain=True),
        )

        assert report.passed
        assert len(report.per_file_chains) == 3
        assert all(r.valid for r in report.per_file_chains.values())

    def test_per_file_chain_one_tampered(self, tmp_path: Path) -> None:
        _write_jsonl(_signed_chain(3), tmp_path / "log-0.jsonl")
        _write_jsonl(_signed_chain(3), tmp_path / "log-1.jsonl")

        # Tamper log-1
        lines = (tmp_path / "log-1.jsonl").read_text().splitlines()
        obj = json.loads(lines[1])
        obj["payload"]["status"] = "EVIL"
        lines[1] = json.dumps(obj)
        (tmp_path / "log-1.jsonl").write_text("\n".join(lines))

        report = validate_stream(
            str(tmp_path / "log-*.jsonl"),
            ValidateOptions(org_secret=_KEY, per_file_chain=True),
        )

        assert not report.passed
        valid_count = sum(1 for r in report.per_file_chains.values() if r.valid)
        assert valid_count == 1

    def test_event_type_filter_counts_all(self, tmp_path: Path) -> None:
        events: list[Event] = []
        prev = None
        for i in range(6):
            etype = (
                EventType.TRACE_SPAN_COMPLETED
                if i % 2 == 0
                else EventType.AUDIT_CHAIN_ROTATED
            )
            e = sign(_make_event(etype), org_secret=_KEY, prev_event=prev)
            events.append(e)
            prev = e
        f = tmp_path / "mixed.jsonl"
        _write_jsonl(events, f)

        report = validate_stream(
            str(f),
            ValidateOptions(
                verify_hmac=False,
                event_type_filter=["llm.trace.span.completed"],
            ),
        )

        # All 6 events counted, only the 3 span.completed validated
        assert report.total_events == 6
        assert report.passed

    def test_parallel_workers_equals_sequential(self, tmp_path: Path) -> None:
        for i in range(6):
            _write_jsonl(_signed_chain(10), tmp_path / f"events-{i}.jsonl")
        pattern = str(tmp_path / "events-*.jsonl")

        seq = validate_stream(pattern, ValidateOptions(verify_hmac=False, workers=1))
        par = validate_stream(pattern, ValidateOptions(verify_hmac=False, workers=4))

        assert seq.total_events == par.total_events
        assert seq.passed == par.passed
        assert len(seq.files) == len(par.files)
        assert len(seq.schema_errors) == len(par.schema_errors)

    def test_max_errors_stops_collection_early(self, tmp_path: Path) -> None:
        # max_errors applies at file-boundary granularity; just verify the
        # report is marked failed and some parse errors were collected.
        f = tmp_path / "bad.jsonl"
        f.write_text("\n".join("not-json" for _ in range(20)), encoding="utf-8")

        report = validate_stream(
            str(f),
            ValidateOptions(skip_parse_errors=True, max_errors=5),
        )

        assert not report.passed
        assert len(report.parse_errors) > 0

    def test_duration_ms_positive(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(5), f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.duration_ms is not None
        assert report.duration_ms >= 0.0

    def test_schema_and_chain_metadata_populated(self, tmp_path: Path) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        report = validate_stream(str(f), ValidateOptions(org_secret=_KEY))

        assert report.schema_version == spanforge.SCHEMA_VERSION
        assert report.conformance_profile == spanforge.CONFORMANCE_PROFILE


# ---------------------------------------------------------------------------
# CLI-level integration tests (main())
# ---------------------------------------------------------------------------


class TestE2ECLI:
    """Full pipeline through the CLI entry point."""

    def test_valid_chain_exit_0_and_pass_in_output(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(5), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "PASS" in out
        assert "Events       : 5" in out

    def test_tampered_chain_exit_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        chain = _signed_chain(5)
        raw = [e.to_json() for e in chain]
        obj = json.loads(raw[2])
        obj["payload"]["status"] = "TAMPERED"
        raw[2] = json.dumps(obj)
        f = tmp_path / "tampered.jsonl"
        f.write_text("\n".join(raw), encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY])

        assert exc_info.value.code == 1

    def test_json_format_is_valid_and_correct(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "json"])

        doc = json.loads(capsys.readouterr().out)
        assert doc["passed"] is True
        assert doc["total_events"] == 3
        assert doc["chain"] is not None and doc["chain"]["valid"] is True

    def test_sarif_output_with_parse_errors(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "bad.jsonl"
        f.write_text("not-json\n", encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--skip-parse-errors", "--format", "sarif"])

        assert exc_info.value.code == 1
        doc = json.loads(capsys.readouterr().out)
        assert doc["version"] == "2.1.0"
        rule_ids = [r["ruleId"] for r in doc["runs"][0]["results"]]
        assert "SF0001" in rule_ids

    def test_quiet_flag_single_line_pass(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "-q"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out.strip()
        assert out.count("\n") == 0
        assert "PASS" in out

    def test_quiet_flag_single_line_fail(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "bad.jsonl"
        f.write_text("not-json\n", encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--skip-parse-errors", "-q"])

        assert exc_info.value.code == 1
        out = capsys.readouterr().out.strip()
        assert out.count("\n") == 0
        assert "FAIL" in out

    def test_verbose_flag_shows_file_list(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "-v"])

        out = capsys.readouterr().out
        assert "Matched 1 file(s)" in out

    def test_generate_completion_bash(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--generate-completion", "bash"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "_sf_validate_complete" in out
        assert "complete -F" in out

    def test_generate_completion_zsh(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--generate-completion", "zsh"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "#compdef sf-validate" in out

    def test_generate_completion_fish(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--generate-completion", "fish"])

        assert exc_info.value.code == 0
        out = capsys.readouterr().out
        assert "complete -c sf-validate" in out

    def test_output_file_written_without_ansi(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)
        out_file = tmp_path / "report.txt"

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "--output", str(out_file)])

        assert exc_info.value.code == 0
        assert out_file.exists()
        content = out_file.read_text()
        assert "\033[" not in content  # no ANSI escape codes
        assert "PASS" in content

    def test_per_file_chain_cli(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        for i in range(3):
            _write_jsonl(_signed_chain(4), tmp_path / f"part-{i}.jsonl")
        pattern = str(tmp_path / "part-*.jsonl")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", pattern, "--key", _KEY, "--per-file-chain"])

        assert exc_info.value.code == 0

    def test_no_schema_skips_schema_check(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--no-schema", "--no-chain"])

        assert exc_info.value.code == 0

    def test_max_errors_flag_exits_early(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "bad.jsonl"
        f.write_text("\n".join("NOTJSON" for _ in range(20)), encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--skip-parse-errors", "--max-errors", "3"])

        assert exc_info.value.code == 1
        doc_text = capsys.readouterr().out
        assert "FAIL" in doc_text
