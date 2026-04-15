"""Tests for the sf-validate CLI entry point."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from spanforge import Event, sign
from spanforge.types import EventType

from sf_validate._cli import main

_KEY = "test-signing-key-01"
_SOURCE = "sf-validate-cli-tests@0.1.0"


def _make_event() -> Event:
    return Event(
        event_type=EventType.TRACE_SPAN_COMPLETED,
        source=_SOURCE,
        payload={"status": "ok"},
    )


def _signed_chain(n: int) -> list[Event]:
    events: list[Event] = []
    prev = None
    for _ in range(n):
        e = sign(_make_event(), org_secret=_KEY, prev_event=prev)
        events.append(e)
        prev = e
    return events


def _write_jsonl(events: list[Event], path: Path) -> None:
    path.write_text("\n".join(e.to_json() for e in events), encoding="utf-8")


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------


class TestExitCodes:
    def test_valid_chain_exits_0(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(3), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY])
        assert exc_info.value.code == 0

    def test_missing_file_exits_2(self, tmp_path, capsys) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(tmp_path / "nope.jsonl"), "--key", _KEY])
        assert exc_info.value.code == 2

    def test_require_chain_no_key_exits_2(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--require-chain"])
        assert exc_info.value.code == 2

    def test_tampered_exits_1(self, tmp_path: Path, capsys) -> None:
        chain = _signed_chain(2)
        lines = [json.loads(e.to_json()) for e in chain]
        lines[0]["payload"] = {"tampered": True}
        (tmp_path / "events.jsonl").write_text(
            "\n".join(json.dumps(l) for l in lines), encoding="utf-8"
        )

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(tmp_path / "events.jsonl"), "--key", _KEY])
        assert exc_info.value.code == 1

    def test_schema_only_pass_exits_0(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--no-chain"])
        assert exc_info.value.code == 0


# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------


class TestOutputFormats:
    def test_text_format_contains_pass(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "text"])

        out = capsys.readouterr().out
        assert "PASS" in out

    def test_json_format_is_valid_json(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "json"])

        out = capsys.readouterr().out
        doc = json.loads(out)
        assert doc["passed"] is True
        assert doc["total_events"] == 2
        assert "schema_errors" in doc
        assert "chain" in doc

    def test_github_format_contains_notice_on_pass(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "github"])

        out = capsys.readouterr().out
        assert "::notice" in out
        assert "PASS" in out

    def test_github_format_contains_error_on_fail(self, tmp_path: Path, capsys) -> None:
        chain = _signed_chain(2)
        lines = [json.loads(e.to_json()) for e in chain]
        lines[1]["payload"] = {"tampered": True}
        f = tmp_path / "events.jsonl"
        f.write_text("\n".join(json.dumps(l) for l in lines), encoding="utf-8")

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "github"])

        out = capsys.readouterr().out
        assert "::error" in out

    def test_json_format_reports_schema_errors(self, tmp_path: Path, capsys) -> None:
        # Build an unsigned (unsigned == invalid signatures) event and force a
        # schema issue by writing raw JSON that is missing required fields.
        f = tmp_path / "bad_schema.jsonl"
        # Write a minimal JSON that is missing required 'source' field
        f.write_text(
            json.dumps({"event_type": "llm.trace.span.completed", "payload": {"x": 1}}) + "\n",
            encoding="utf-8",
        )

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--format", "json", "--no-chain", "--skip-parse-errors"])

        out = capsys.readouterr().out
        # May fail to parse (missing required fields) or catch schema error
        doc = json.loads(out)
        # Either schema_errors or parse_errors should be non-empty
        assert doc["passed"] is False or (
            len(doc["schema_errors"]) > 0 or len(doc["parse_errors"]) > 0
        )


# ---------------------------------------------------------------------------
# --version flag
# ---------------------------------------------------------------------------


class TestVersion:
    def test_version_flag(self, capsys) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(["--version"])
        assert exc_info.value.code == 0
        out = capsys.readouterr()
        combined = out.out + out.err
        assert "sf-validate" in combined
        assert "spanforge" in combined


# ---------------------------------------------------------------------------
# New CLI flags
# ---------------------------------------------------------------------------


class TestOutputFlag:
    def test_output_file_written(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)
        out_file = tmp_path / "report.json"

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "json",
                  "--output", str(out_file)])

        assert out_file.exists()
        import json as _json
        doc = _json.loads(out_file.read_text())
        assert doc["passed"] is True

    def test_output_also_printed_to_stdout(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)
        out_file = tmp_path / "report.txt"

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY,
                  "--output", str(out_file)])

        stdout = capsys.readouterr().out
        assert "PASS" in stdout or "FAIL" in stdout


class TestStrictFlag:
    def test_strict_exits_1_without_key(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--strict"])
        assert exc_info.value.code == 1

    def test_strict_exits_0_with_valid_key(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "--strict"])
        assert exc_info.value.code == 0


class TestPerFileChainFlag:
    def test_per_file_chain_flag_accepted(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "--per-file-chain"])
        assert exc_info.value.code == 0

    def test_per_file_chain_in_json_output(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY,
                  "--per-file-chain", "--format", "json"])

        import json as _json
        doc = _json.loads(capsys.readouterr().out)
        assert "per_file_chains" in doc
        assert len(doc["per_file_chains"]) == 1


class TestMaxErrorsFlag:
    def test_max_errors_flag_accepted(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "--max-errors", "5"])
        assert exc_info.value.code == 0


class TestEventTypeFlag:
    def test_event_type_flag_accepted(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY,
                  "--event-type", "llm.trace.span.completed"])
        assert exc_info.value.code == 0

    def test_event_type_filter_skips_non_matching(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--no-chain",
                  "--event-type", "nonexistent.event.type",
                  "--format", "json"])

        import json as _json
        doc = _json.loads(capsys.readouterr().out)
        # Events were parsed but filtered from validation; still counted
        assert doc["total_events"] == 2


class TestKeyMapFlag:
    def test_key_map_flag_accepted(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY,
                  "--key-map", "EVT01:new-key"])
        assert exc_info.value.code == 0


class TestKeyFileFlag:
    def test_key_file_loads_key(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)
        key_file = tmp_path / "signing.key"
        key_file.write_text(_KEY + "\n", encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key-file", str(key_file)])
        assert exc_info.value.code == 0

    def test_key_file_missing_exits_2(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(1), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key-file", str(tmp_path / "nonexistent.key")])
        assert exc_info.value.code == 2

    def test_key_file_takes_precedence_over_key(self, tmp_path: Path, capsys) -> None:
        """--key-file overrides --key."""
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)
        key_file = tmp_path / "signing.key"
        key_file.write_text(_KEY + "\n", encoding="utf-8")

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key-file", str(key_file),
                  "--key", "wrong-key-should-be-ignored"])
        assert exc_info.value.code == 0


class TestJunitFormatFlag:
    def test_junit_format_is_xml(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "junit"])

        out = capsys.readouterr().out
        assert "<?xml" in out
        assert "<testsuite" in out


# ---------------------------------------------------------------------------
# New CLI flags (round 2)
# ---------------------------------------------------------------------------


class TestSarifFormatFlag:
    def test_sarif_format_is_valid_json(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--format", "sarif"])

        doc = json.loads(capsys.readouterr().out)
        assert doc["version"] == "2.1.0"
        assert doc["runs"][0]["tool"]["driver"]["name"] == "sf-validate"


class TestVerboseFlag:
    def test_verbose_shows_file_list(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--no-chain", "--verbose"])

        out = capsys.readouterr().out
        assert "Matched" in out
        assert str(f) in out

    def test_verbose_includes_normal_report(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "-v"])

        out = capsys.readouterr().out
        assert "PASS" in out


class TestQuietFlag:
    def test_quiet_prints_one_line(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--quiet"])

        out = capsys.readouterr().out.strip()
        # Only one non-empty line
        lines = [l for l in out.splitlines() if l.strip()]
        assert len(lines) == 1
        assert "PASS" in lines[0]

    def test_quiet_fail_shows_fail(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        # Tamper event 0
        chain = _signed_chain(2)
        lines_j = [json.loads(e.to_json()) for e in chain]
        lines_j[0]["payload"] = {"tampered": True}
        f.write_text("\n".join(json.dumps(l) for l in lines_j), encoding="utf-8")

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "-q"])

        out = capsys.readouterr().out.strip()
        assert "FAIL" in out


class TestNoColorFlag:
    def test_no_color_flag_suppresses_ansi(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit):
            main(["--input", str(f), "--key", _KEY, "--no-color"])

        out = capsys.readouterr().out
        assert "\033[" not in out


class TestStdinInput:
    def test_stdin_input(self, tmp_path: Path, capsys, monkeypatch) -> None:
        import io

        events = _signed_chain(2)
        jsonl = "\n".join(e.to_json() for e in events)
        monkeypatch.setattr("sys.stdin", io.StringIO(jsonl))

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", "-", "--key", _KEY])
        assert exc_info.value.code == 0

    def test_stdin_shows_stdin_in_report(self, tmp_path: Path, capsys, monkeypatch) -> None:
        import io

        events = _signed_chain(1)
        jsonl = "\n".join(e.to_json() for e in events)
        monkeypatch.setattr("sys.stdin", io.StringIO(jsonl))

        with pytest.raises(SystemExit):
            main(["--input", "-", "--no-chain", "--format", "json"])

        doc = json.loads(capsys.readouterr().out)
        assert "<stdin>" in doc["files"]


class TestWorkersFlag:
    def test_workers_flag_accepted(self, tmp_path: Path, capsys) -> None:
        f = tmp_path / "events.jsonl"
        _write_jsonl(_signed_chain(2), f)

        with pytest.raises(SystemExit) as exc_info:
            main(["--input", str(f), "--key", _KEY, "--workers", "2"])
        assert exc_info.value.code == 0

