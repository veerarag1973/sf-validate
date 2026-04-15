"""Tests for sf_validate._report formatters."""

from __future__ import annotations

import json

import spanforge
from spanforge.signing import ChainVerificationResult

from sf_validate._report import format_report
from sf_validate._validator import ParseError, SchemaError, ValidationReport


def _make_report(
    *,
    passed: bool = True,
    schema_errors: list[SchemaError] | None = None,
    parse_errors: list[ParseError] | None = None,
    chain: ChainVerificationResult | None = None,
    total_events: int = 5,
) -> ValidationReport:
    return ValidationReport(
        files=["audit.jsonl"],
        total_events=total_events,
        parse_errors=parse_errors or [],
        schema_errors=schema_errors or [],
        chain=chain,
        passed=passed,
    )


def _valid_chain() -> ChainVerificationResult:
    return ChainVerificationResult(
        valid=True,
        first_tampered=None,
        gaps=[],
        tampered_count=0,
        tombstone_count=0,
        tombstone_event_ids=[],
    )


def _invalid_chain() -> ChainVerificationResult:
    return ChainVerificationResult(
        valid=False,
        first_tampered="EVT_001",
        gaps=["EVT_002"],
        tampered_count=1,
        tombstone_count=0,
        tombstone_event_ids=[],
    )


class TestTextFormat:
    def test_pass_contains_result_pass(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "text")
        assert "PASS" in out

    def test_fail_contains_result_fail(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "text")
        assert "FAIL" in out

    def test_schema_errors_listed(self) -> None:
        se = SchemaError(lineno=7, event_id="EVT_X", field="source", message="required field missing")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "text")
        assert "line 7" in out
        assert "source" in out

    def test_chain_skipped_message(self) -> None:
        r = _make_report(passed=True, chain=None)
        out = format_report(r, "text")
        assert "skipped" in out

    def test_schema_version_present(self) -> None:
        r = _make_report()
        out = format_report(r, "text")
        assert spanforge.SCHEMA_VERSION in out


class TestJsonFormat:
    def test_output_is_valid_json(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        doc = json.loads(format_report(r, "json"))
        assert isinstance(doc, dict)

    def test_passed_field(self) -> None:
        doc = json.loads(format_report(_make_report(passed=True), "json"))
        assert doc["passed"] is True

    def test_chain_null_when_skipped(self) -> None:
        r = _make_report(passed=True, chain=None)
        doc = json.loads(format_report(r, "json"))
        assert doc["chain"] is None

    def test_schema_errors_serialized(self) -> None:
        se = SchemaError(lineno=3, event_id="E1", field="payload", message="empty")
        r = _make_report(passed=False, schema_errors=[se])
        doc = json.loads(format_report(r, "json"))
        assert len(doc["schema_errors"]) == 1
        assert doc["schema_errors"][0]["lineno"] == 3
        assert doc["schema_errors"][0]["field"] == "payload"

    def test_chain_fields_present(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        doc = json.loads(format_report(r, "json"))
        assert doc["chain"]["tampered_count"] == 1
        assert doc["chain"]["first_tampered"] == "EVT_001"
        assert "EVT_002" in doc["chain"]["gaps"]


class TestGithubFormat:
    def test_notice_on_pass(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "github")
        assert "::notice" in out
        assert "PASS" in out

    def test_error_on_fail(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "github")
        assert "::error" in out
        assert "FAIL" in out

    def test_schema_error_annotation(self) -> None:
        se = SchemaError(lineno=5, event_id="E1", field="source", message="missing")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "github")
        assert "::error" in out
        assert "line=5" in out

    def test_chain_gap_annotation(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "github")
        assert "EVT_002" in out

    def test_file_attr_single_file(self) -> None:
        se = SchemaError(lineno=1, event_id="E1", field="source", message="missing",
                         filename="audit.jsonl")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "github")
        assert "file=audit.jsonl" in out

    def test_schema_error_no_file_attr_when_filename_empty(self) -> None:
        se = SchemaError(lineno=5, event_id="E1", field="source", message="missing")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "github")
        # No file= annotation because se.filename is empty
        assert "file=" not in out.split("::error")[1].split("::")[0]


class TestJunitFormat:
    def test_output_is_valid_xml(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "junit")
        import xml.etree.ElementTree as ET
        root = ET.fromstring(out.split("\n", 1)[1])  # skip XML declaration
        assert root.tag == "testsuite"

    def test_pass_has_compliance_testcase(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "junit")
        assert "compliance:summary" in out

    def test_schema_error_becomes_failure(self) -> None:
        se = SchemaError(lineno=3, event_id="E1", field="payload", message="empty",
                         filename="test.jsonl")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "junit")
        assert 'type="SchemaError"' in out
        assert "schema:test.jsonl:3" in out

    def test_chain_error_becomes_failure(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "junit")
        assert 'type="ChainError"' in out

    def test_failures_count_matches(self) -> None:
        se = SchemaError(lineno=1, event_id="E", field="f", message="m")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "junit")
        assert 'failures="1"' in out


class TestTextFilenameAndDuration:
    def test_schema_error_shows_filename(self) -> None:
        se = SchemaError(lineno=7, event_id="EVT_X", field="source",
                         message="missing", filename="myfile.jsonl")
        r = _make_report(passed=False, schema_errors=[se])
        out = format_report(r, "text")
        assert "myfile.jsonl" in out

    def test_duration_shown_when_set(self) -> None:
        r = _make_report(passed=True)
        r.duration_ms = 42.5
        out = format_report(r, "text")
        assert "Duration" in out
        assert "42.5" in out

    def test_duration_absent_when_none(self) -> None:
        r = _make_report(passed=True)
        # duration_ms is None by default
        out = format_report(r, "text")
        assert "Duration" not in out


class TestJsonNewFields:
    def test_filename_in_schema_errors(self) -> None:
        se = SchemaError(lineno=1, event_id="E", field="f", message="m",
                         filename="x.jsonl")
        r = _make_report(passed=False, schema_errors=[se])
        doc = json.loads(format_report(r, "json"))
        assert doc["schema_errors"][0]["filename"] == "x.jsonl"

    def test_duration_ms_in_json(self) -> None:
        r = _make_report(passed=True)
        r.duration_ms = 123.4
        doc = json.loads(format_report(r, "json"))
        assert abs(doc["duration_ms"] - 123.4) < 0.01

    def test_sf_validate_version_not_hardcoded(self) -> None:
        from sf_validate._version import __version__
        r = _make_report(passed=True)
        doc = json.loads(format_report(r, "json"))
        assert doc["sf_validate_version"] == __version__


class TestOutputFormatExport:
    def test_output_format_importable_from_package(self) -> None:
        from sf_validate import OutputFormat
        assert "text" in OutputFormat.__args__  # type: ignore[attr-defined]
        assert "junit" in OutputFormat.__args__  # type: ignore[attr-defined]
        assert "sarif" in OutputFormat.__args__  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# SARIF format
# ---------------------------------------------------------------------------


class TestSarifFormat:
    def test_output_is_valid_json(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        doc = json.loads(format_report(r, "sarif"))
        assert isinstance(doc, dict)

    def test_sarif_version_field(self) -> None:
        r = _make_report(passed=True)
        doc = json.loads(format_report(r, "sarif"))
        assert doc["version"] == "2.1.0"

    def test_sarif_has_runs(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        doc = json.loads(format_report(r, "sarif"))
        assert len(doc["runs"]) == 1
        assert doc["runs"][0]["tool"]["driver"]["name"] == "sf-validate"

    def test_parse_error_becomes_result(self) -> None:
        pe = ParseError(lineno=3, reason="bad json", filename="audit.jsonl")
        r = _make_report(passed=False, parse_errors=[pe])
        doc = json.loads(format_report(r, "sarif"))
        results = doc["runs"][0]["results"]
        assert any(res["ruleId"] == "SF0001" for res in results)

    def test_schema_error_becomes_result(self) -> None:
        se = SchemaError(lineno=5, event_id="E1", field="source",
                         message="missing", filename="audit.jsonl")
        r = _make_report(passed=False, schema_errors=[se])
        doc = json.loads(format_report(r, "sarif"))
        results = doc["runs"][0]["results"]
        assert any(res["ruleId"] == "SF0002" for res in results)

    def test_chain_error_becomes_result(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        doc = json.loads(format_report(r, "sarif"))
        results = doc["runs"][0]["results"]
        assert any(res["ruleId"] == "SF0003" for res in results)

    def test_pass_has_no_results(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        doc = json.loads(format_report(r, "sarif"))
        assert doc["runs"][0]["results"] == []


# ---------------------------------------------------------------------------
# Color output
# ---------------------------------------------------------------------------


class TestColorOutput:
    def test_color_true_injects_ansi_in_pass(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "text", color=True)
        # Green ANSI code should be present for PASS
        assert "\033[" in out

    def test_color_false_no_ansi(self) -> None:
        r = _make_report(passed=True, chain=_valid_chain())
        out = format_report(r, "text", color=False)
        assert "\033[" not in out

    def test_color_false_fail_no_ansi(self) -> None:
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "text", color=False)
        assert "\033[" not in out
        assert "FAIL" in out

    def test_color_true_fail_has_red(self) -> None:
        from sf_validate._color import RED
        r = _make_report(passed=False, chain=_invalid_chain())
        out = format_report(r, "text", color=True)
        assert RED in out

