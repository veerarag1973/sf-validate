"""Tests for watch-mode helpers in sf_validate._cli."""

from __future__ import annotations

import argparse
import time
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from spanforge import Event, sign
from spanforge.types import EventType

from sf_validate._cli import (
    _HAS_WATCHDOG,
    _get_pattern_mtimes,
    _watch_loop,
    _watch_loop_polling,
)
from sf_validate._validator import ValidateOptions

_KEY = "test-key"
_SOURCE = "sf-validate-watch-tests@0.1.0"


def _make_valid_jsonl(n: int = 2) -> str:
    events: list[Event] = []
    prev = None
    for _ in range(n):
        e = sign(
            Event(
                event_type=EventType.TRACE_SPAN_COMPLETED,
                source=_SOURCE,
                payload={},
            ),
            org_secret=_KEY,
            prev_event=prev,
        )
        events.append(e)
        prev = e
    return "\n".join(e.to_json() for e in events) + "\n"


# ---------------------------------------------------------------------------
# _get_pattern_mtimes
# ---------------------------------------------------------------------------


class TestGetPatternMtimes:
    def test_returns_empty_for_no_match(self, tmp_path: Path) -> None:
        result = _get_pattern_mtimes(str(tmp_path / "*.jsonl"))
        assert result == {}

    def test_returns_mtimes_for_existing_files(self, tmp_path: Path) -> None:
        f1 = tmp_path / "a.jsonl"
        f2 = tmp_path / "b.jsonl"
        f1.write_text("x\n")
        f2.write_text("y\n")
        pattern = str(tmp_path / "*.jsonl")
        result = _get_pattern_mtimes(pattern)
        assert set(result.keys()) == {str(f1), str(f2)}
        for v in result.values():
            assert isinstance(v, float)

    def test_comma_separated_patterns(self, tmp_path: Path) -> None:
        f1 = tmp_path / "one.jsonl"
        f2 = tmp_path / "two.jsonl"
        f1.write_text("x\n")
        f2.write_text("y\n")
        pattern = f"{f1},{f2}"
        result = _get_pattern_mtimes(pattern)
        assert str(f1) in result
        assert str(f2) in result

    def test_mtime_changes_when_file_modified(self, tmp_path: Path) -> None:
        f = tmp_path / "ev.jsonl"
        f.write_text("first\n")
        result1 = _get_pattern_mtimes(str(f))
        time.sleep(0.05)
        f.write_text("second\n")
        result2 = _get_pattern_mtimes(str(f))
        assert result2[str(f)] >= result1[str(f)]

    def test_graceful_on_oserror(self, tmp_path: Path) -> None:
        """If stat fails (race), the path gets mtime 0.0 — no exception raised."""
        f = tmp_path / "gone.jsonl"
        f.write_text("x\n")
        with patch("os.stat", side_effect=OSError("no stat")):
            result = _get_pattern_mtimes(str(f))
        # path present with 0.0
        assert result.get(str(f)) == 0.0


# ---------------------------------------------------------------------------
# _watch_loop_polling — single-cycle test using KeyboardInterrupt injection
# ---------------------------------------------------------------------------


def _make_args(input_pattern: str, *, output: str | None = None) -> argparse.Namespace:
    ns = argparse.Namespace()
    ns.input = input_pattern
    ns.output = output
    ns.format = "text"
    ns.color = False
    ns.no_color = True
    ns.key = _KEY
    ns.watch = True
    ns.watch_interval = 0.0
    ns.quiet = False
    ns.verbose = False
    return ns


class TestWatchLoopPolling:
    def test_initial_validation_runs_on_file_found(self, tmp_path: Path) -> None:
        """Polling loop performs initial validation when a file exists."""
        f = tmp_path / "events.jsonl"
        f.write_text(_make_valid_jsonl())

        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        printed: list[str] = []

        # Inject KeyboardInterrupt after the first sleep so the loop exits cleanly
        sleep_calls = [0]

        def fake_sleep(_: float) -> None:
            sleep_calls[0] += 1
            if sleep_calls[0] >= 1:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()

            with patch("builtins.print", side_effect=lambda *a, **kw: printed.append(str(a))):
                _watch_loop_polling(args, options, use_color=False)

        # At least one print containing "Files changed" or "re-validating" occurred
        combined = " ".join(printed)
        assert "re-validating" in combined or "PASS" in combined or "FAIL" in combined

    def test_no_match_prints_waiting_message(self, tmp_path: Path) -> None:
        """Polling loop prints 'No files matched' when glob yields nothing."""
        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(tmp_path / "*.jsonl"))

        printed: list[str] = []
        sleep_calls = [0]

        def fake_sleep(_: float) -> None:
            sleep_calls[0] += 1
            if sleep_calls[0] >= 1:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()

            with patch("builtins.print", side_effect=lambda *a, **kw: printed.append(str(a))):
                _watch_loop_polling(args, options, use_color=False)

        combined = " ".join(printed)
        assert "No files matched" in combined or "waiting" in combined

    def test_change_detection_triggers_revalidation(self, tmp_path: Path) -> None:
        """Polling loop re-validates when mtime changes between iterations."""
        f = tmp_path / "events.jsonl"
        f.write_text(_make_valid_jsonl())

        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        printed: list[str] = []
        sleep_calls = [0]

        def fake_sleep(_: float) -> None:
            sleep_calls[0] += 1
            # On second sleep, update the file to trigger re-validation
            if sleep_calls[0] == 1:
                time.sleep(0.05)
                f.write_text(_make_valid_jsonl(3))
            if sleep_calls[0] >= 2:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()

            with patch("builtins.print", side_effect=lambda *a, **kw: printed.append(str(a))):
                _watch_loop_polling(args, options, use_color=False)

        combined = " ".join(printed)
        # Should have seen at least one "re-validating" message
        assert "re-validating" in combined

    def test_writes_output_file_when_output_specified(self, tmp_path: Path) -> None:
        """Polling loop writes formatted output to --output file if specified."""
        f = tmp_path / "events.jsonl"
        f.write_text(_make_valid_jsonl())
        out_file = tmp_path / "report.txt"

        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f), output=str(out_file))

        sleep_calls = [0]

        def fake_sleep(_: float) -> None:
            sleep_calls[0] += 1
            if sleep_calls[0] >= 1:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()
            with patch("builtins.print"):
                _watch_loop_polling(args, options, use_color=False)

        assert out_file.exists()
        content = out_file.read_text()
        assert "PASS" in content or "FAIL" in content


# ---------------------------------------------------------------------------
# _watch_loop dispatcher
# ---------------------------------------------------------------------------


class TestWatchLoopDispatcher:
    def test_dispatches_to_polling_when_no_watchdog(self, tmp_path: Path) -> None:
        """_watch_loop calls _watch_loop_polling when _HAS_WATCHDOG is False."""
        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl())
        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        with patch("sf_validate._cli._HAS_WATCHDOG", False):
            with patch("sf_validate._cli._watch_loop_polling") as mock_polling:
                with patch("sf_validate._cli._watch_loop_watchdog") as mock_watchdog:
                    _watch_loop(args, options, use_color=False)

        mock_polling.assert_called_once_with(args, options, False)
        mock_watchdog.assert_not_called()

    def test_dispatches_to_watchdog_when_available(self, tmp_path: Path) -> None:
        """_watch_loop calls _watch_loop_watchdog when _HAS_WATCHDOG is True."""
        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl())
        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        with patch("sf_validate._cli._HAS_WATCHDOG", True):
            with patch("sf_validate._cli._watch_loop_polling") as mock_polling:
                with patch("sf_validate._cli._watch_loop_watchdog") as mock_watchdog:
                    _watch_loop(args, options, use_color=False)

        mock_watchdog.assert_called_once_with(args, options, False)
        mock_polling.assert_not_called()


# ---------------------------------------------------------------------------
# Error-path: polling loop continues on OSError / ValueError
# ---------------------------------------------------------------------------


class TestWatchLoopPollingErrorPaths:
    def test_oserror_during_validate_is_printed_not_raised(self, tmp_path: Path, capsys) -> None:
        """An OSError during re-validation is printed and the loop continues."""
        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl())
        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        call_count = [0]

        def fake_sleep(_: float) -> None:
            call_count[0] += 1
            if call_count[0] >= 2:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()
            with patch("sf_validate._cli.validate_stream", side_effect=OSError("disk read error")):
                _watch_loop_polling(args, options, use_color=False)

        captured = capsys.readouterr()
        assert "disk read error" in captured.err

    def test_valueerror_during_validate_is_printed_not_raised(self, tmp_path: Path, capsys) -> None:
        """A ValueError during re-validation is printed and the loop continues."""
        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl())
        options = ValidateOptions(org_secret=_KEY)
        args = _make_args(str(f))

        call_count = [0]

        def fake_sleep(_: float) -> None:
            call_count[0] += 1
            if call_count[0] >= 2:
                raise KeyboardInterrupt

        with patch("sf_validate._cli._time") as mock_time:
            mock_time.sleep.side_effect = fake_sleep
            mock_time.localtime.return_value = time.localtime()
            with patch("sf_validate._cli.validate_stream", side_effect=ValueError("bad config")):
                _watch_loop_polling(args, options, use_color=False)

        captured = capsys.readouterr()
        assert "bad config" in captured.err


# ---------------------------------------------------------------------------
# Event-type filter zero-match warning
# ---------------------------------------------------------------------------


class TestEventTypeFilterWarning:
    def test_zero_match_filter_emits_warning(self, tmp_path: Path) -> None:
        """validate_stream warns when event_type_filter matches 0 of N events."""
        import warnings
        from sf_validate._validator import validate_stream

        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl(n=3))

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            validate_stream(
                str(f),
                ValidateOptions(
                    event_type_filter=["llm.trace.span.complteed"],  # intentional typo
                    verify_hmac=False,
                ),
            )

        assert any("event_type_filter" in str(w.message) for w in caught)
        assert any("0 of" in str(w.message) for w in caught)

    def test_matching_filter_does_not_warn(self, tmp_path: Path) -> None:
        """No warning when the filter actually matches some events."""
        import warnings
        from sf_validate._validator import validate_stream
        from spanforge.types import EventType

        f = tmp_path / "ev.jsonl"
        f.write_text(_make_valid_jsonl(n=2))

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            validate_stream(
                str(f),
                ValidateOptions(
                    event_type_filter=[str(EventType.TRACE_SPAN_COMPLETED)],
                    verify_hmac=False,
                ),
            )

        filter_warns = [w for w in caught if "event_type_filter" in str(w.message)]
        assert filter_warns == []
