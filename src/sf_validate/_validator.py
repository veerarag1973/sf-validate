"""Core validation logic for sf-validate.

Reuses from spanforge 2.0.2:
  - ``spanforge.validate_event``    — RFC-0001 JSON schema validation
  - ``spanforge.verify_chain``      — HMAC-SHA256 chain + gap verification
  - ``spanforge.ChainVerificationResult`` — result dataclass
  - ``spanforge.KeyResolver``       — for multi-tenant key resolution
  - ``spanforge.SchemaValidationError``, ``DeserializationError`` — exceptions
  - ``spanforge.SCHEMA_VERSION``, ``spanforge.CONFORMANCE_PROFILE``

New in sf-validate (not present as a single combined operation in spanforge):
  - ``ValidateOptions``   — unified config dataclass for the combined gate
  - ``SchemaError``       — per-event schema violation with source line number + filename
  - ``ParseError``        — per-line parse failure with source line number
  - ``ValidationReport``  — unified report: parse errors + schema errors + chain result
  - ``validate_stream``   — single combined pass (schema + chain) over a JSONL file.
    Supports per-file chain verification, event-type filtering, max-error threshold,
    strict mode, multi-tenant key resolution, and wall-clock timing.
"""

from __future__ import annotations

import glob
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import spanforge
from spanforge import (
    CONFORMANCE_PROFILE,
    SCHEMA_VERSION,
    ChainVerificationResult,
    DeserializationError,
    SchemaValidationError,
    validate_event,
    verify_chain,
)
from spanforge.event import Event

if TYPE_CHECKING:
    from spanforge import KeyResolver


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SchemaError:
    """A single per-event RFC-0001 schema validation failure.

    Attributes:
        lineno:    1-based line number in the source JSONL file.
        event_id:  The event_id field of the failing event, or ``None`` if the
                   event could not be parsed at all.
        field:     The dotted JSON path to the failing field.
        message:   Human-readable reason string.
        filename:  Path to the JSONL file containing the failing event.
    """

    lineno: int
    event_id: str | None
    field: str
    message: str
    filename: str = ""


@dataclass(frozen=True)
class ParseError:
    """A JSONL line that could not be deserialized into an Event.

    Attributes:
        lineno:   1-based line number in the source JSONL file.
        reason:   The underlying error message.
        filename: Path to the file containing the bad line.
    """

    lineno: int
    reason: str
    filename: str


@dataclass
class ValidationReport:
    """Unified compliance report for one or more JSONL files.

    Attributes:
        files:            Paths that were processed (expanded from glob).
        total_events:     Total number of successfully parsed events.
        parse_errors:     Lines that failed to deserialize.
        schema_errors:    Per-event RFC-0001 schema violations.
        chain:            HMAC chain-verification result (``None`` if no signing key
                          was provided or no events were found).  When
                          ``per_file_chain`` is enabled this is an aggregate of all
                          per-file results.
        per_file_chains:  Per-file chain results when ``ValidateOptions.per_file_chain``
                          is ``True``.  Maps file path → ``ChainVerificationResult``.
        schema_version:   The spanforge schema version constant (``"2.0"``).
        conformance_profile: The spanforge conformance profile string.
        passed:           ``True`` only when there are no parse errors, no schema
                          errors, and the chain is valid (or no key was supplied
                          and ``require_chain`` is ``False``).
        duration_ms:      Wall-clock time spent in :func:`validate_stream`, in
                          milliseconds.
    """

    files: list[str] = field(default_factory=list)
    total_events: int = 0
    parse_errors: list[ParseError] = field(default_factory=list)
    schema_errors: list[SchemaError] = field(default_factory=list)
    chain: ChainVerificationResult | None = None
    per_file_chains: dict[str, ChainVerificationResult] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
    conformance_profile: str = CONFORMANCE_PROFILE
    passed: bool = False
    duration_ms: float | None = None


@dataclass
class ValidateOptions:
    """Configuration for :func:`validate_stream`.

    Attributes:
        org_secret:         HMAC signing key.  When ``None`` the chain check is
                            skipped unless ``require_chain`` is ``True``.
        key_map:            Optional ``{rotation_event_id: new_secret}`` dict
                            forwarded directly to ``spanforge.verify_chain``.
        key_resolver:       Optional :class:`~spanforge.KeyResolver` for per-org key
                            resolution in multi-tenant chains.  Forwarded directly to
                            ``spanforge.verify_chain``.
        require_chain:      When ``True``, the absence of a signing key is an
                            error rather than a skip.  Default: ``False``.
        validate_schema:    Run per-event JSON schema validation.  Default: ``True``.
        verify_hmac:        Run HMAC chain verification.  Default: ``True``.
        per_file_chain:     When ``True``, each matched file is verified as an
                            independent chain (e.g. log-rotated files) rather than
                            concatenating all events into one chain.  Results are
                            stored in :attr:`ValidationReport.per_file_chains`.
                            Default: ``False``.
        skip_parse_errors:  Do not abort on deserialization failures — treat bad lines
                            as parse errors in the report instead.  Default: ``False``.
        max_errors:         Stop collecting errors and return early once this many total
                            errors (parse + schema) have been found.  ``None`` means no
                            limit.  Default: ``None``.
        event_type_filter:  If set, only validate events whose ``event_type`` is in
                            this list.  Other events are still counted in
                            ``total_events`` but skipped for schema and chain checks.
                            Default: ``None`` (all events validated).
        strict:             When ``True``, a skipped chain check (``verify_hmac`` is
                            ``True`` but no signing key is available) is treated as a
                            failure rather than a silent skip.  Default: ``False``.
        workers:            Number of parallel file-reading threads.  ``None`` = auto
                            (1 for a single file, ``min(len(files), 4)`` for multiple).
                            Increasing this helps when validating many large JSONL files
                            across a glob.  Default: ``None``.
    """

    org_secret: str | None = None
    key_map: dict[str, str] | None = None
    key_resolver: KeyResolver | None = None
    require_chain: bool = False
    validate_schema: bool = True
    verify_hmac: bool = True
    per_file_chain: bool = False
    skip_parse_errors: bool = False
    max_errors: int | None = None
    event_type_filter: list[str] | None = None
    strict: bool = False
    workers: int | None = None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _collect_files(pattern: str) -> list[str]:
    """Expand *pattern* to a sorted list of concrete file paths.

    Accepts a plain path, a glob, or a list of paths/globs separated by commas.
    """
    paths: list[str] = []
    for part in pattern.split(","):
        part = part.strip()
        expanded = sorted(glob.glob(part, recursive=True))
        if expanded:
            paths.extend(expanded)
        else:
            # treat as a literal path so the caller gets a meaningful error
            paths.append(part)
    return paths


def _read_file_with_linenos(
    path: str,
    skip_errors: bool,
) -> tuple[list[tuple[int, Event]], list[ParseError]]:
    """Read *path* line-by-line and return (events_with_lineno, parse_errors).

    Uses a streaming ``open()`` rather than ``Path.read_text()`` so that very
    large JSONL files are processed with O(1) memory overhead per line.

    Reuses ``Event.from_json`` exactly as spanforge does internally in
    ``EventStream.from_file`` and ``iter_file``, but preserves 1-based
    line numbers for attribution in :class:`SchemaError` and :class:`ParseError`.
    """
    events: list[tuple[int, Event]] = []
    parse_errors: list[ParseError] = []

    with open(path, encoding="utf-8") as fh:
        for lineno, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = Event.from_json(line)
                events.append((lineno, event))
            except (DeserializationError, ValueError, KeyError) as exc:
                pe = ParseError(lineno=lineno, reason=str(exc), filename=path)
                if not skip_errors:
                    raise DeserializationError(
                        reason=f"line {lineno}: {exc}",
                        source_hint=path,
                    ) from exc
                parse_errors.append(pe)

    return events, parse_errors


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_stream(
    pattern: str,
    options: ValidateOptions | None = None,
) -> ValidationReport:
    """Run the combined RFC-0001 compliance gate over *pattern*.

    Performs per-event JSON schema validation (``spanforge.validate_event``) and
    HMAC chain verification (``spanforge.verify_chain``) in a single combined pass,
    returning a unified :class:`ValidationReport`.

    Neither spanforge's ``validate`` command nor its ``audit verify`` command does
    both operations simultaneously; that combined gate is the sole new logic in
    sf-validate.

    Args:
        pattern:  Path, comma-separated paths, or glob pattern
                  (e.g. ``"audit-*.jsonl"`` or ``"logs/2026/**/*.jsonl"``).
        options:  :class:`ValidateOptions` controlling which checks to run and
                  what signing key to use.  Defaults to schema-only validation.

    Returns:
        A :class:`ValidationReport` summarising all findings.

    Raises:
        FileNotFoundError: If *pattern* matches no files.
        ``spanforge.DeserializationError``: On a malformed line when
            ``options.skip_parse_errors`` is ``False``.
        ``spanforge.SigningError``: If the signing key is blank.
        ValueError: If ``require_chain=True`` and no signing key is available.
    """
    opts = options or ValidateOptions()
    _t0 = time.monotonic()

    # Resolve key from options or environment
    org_secret: str | None = opts.org_secret or os.environ.get("SPANFORGE_SIGNING_KEY") or None

    if opts.require_chain and not org_secret:
        raise ValueError(
            "No signing key supplied and require_chain=True. "
            "Pass --key or set SPANFORGE_SIGNING_KEY."
        )

    # Expand glob
    files = _collect_files(pattern)
    missing = [f for f in files if not Path(f).exists()]
    if missing:
        raise FileNotFoundError(f"No file(s) found: {', '.join(missing)}")

    report = ValidationReport(files=files)

    all_events: list[Event] = []
    per_file_events: dict[str, list[Event]] = {}
    error_count = 0
    total_parsed = 0  # all successfully deserialized events, regardless of filter

    # ── File reading (sequential or parallel) ──────────────────────────────
    _workers = (
        opts.workers
        if opts.workers is not None
        else (min(len(files), 4) if len(files) > 1 else 1)
    )
    _ReadResult = tuple[list[tuple[int, Event]], list[ParseError]]
    _read_results: list[_ReadResult]
    if _workers > 1 and len(files) > 1:
        with ThreadPoolExecutor(max_workers=_workers) as _pool:
            _futures = [
                _pool.submit(_read_file_with_linenos, f, opts.skip_parse_errors)
                for f in files
            ]
            _read_results = [fut.result() for fut in _futures]
    else:
        _read_results = [
            _read_file_with_linenos(f, opts.skip_parse_errors) for f in files
        ]

    # ── Pass 1: deserialize + optional per-event schema validation ─────────
    for fpath, (events_with_lineno, parse_errs) in zip(files, _read_results):
        report.parse_errors.extend(parse_errs)
        error_count += len(parse_errs)
        # Check max_errors threshold after collecting parse errors for this file
        if opts.max_errors is not None and error_count >= opts.max_errors:
            report.total_events = total_parsed
            report.passed = False
            report.duration_ms = (time.monotonic() - _t0) * 1000
            return report

        file_events: list[Event] = []
        for lineno, event in events_with_lineno:
            total_parsed += 1  # count every successfully parsed event
            # Apply event-type filter if set (EventType inherits str so `in` works)
            if opts.event_type_filter is not None:
                if event.event_type not in opts.event_type_filter:
                    continue

            all_events.append(event)
            file_events.append(event)

            if opts.validate_schema:
                try:
                    # Delegates entirely to spanforge.validate_event
                    validate_event(event)
                except SchemaValidationError as exc:
                    report.schema_errors.append(
                        SchemaError(
                            lineno=lineno,
                            event_id=event.event_id,
                            field=getattr(exc, "field", "<unknown>"),
                            message=str(exc),
                            filename=fpath,
                        )
                    )
                    error_count += 1
                    if opts.max_errors is not None and error_count >= opts.max_errors:
                        # Hard-stop: return with whatever we have so far
                        report.total_events = total_parsed
                        report.passed = False
                        report.duration_ms = (time.monotonic() - _t0) * 1000
                        return report

        per_file_events[fpath] = file_events

    report.total_events = total_parsed

    # Warn if a filter was set but matched nothing — likely a typo.
    if (
        opts.event_type_filter is not None
        and not all_events
        and total_parsed > 0
    ):
        import warnings
        warnings.warn(
            f"event_type_filter {opts.event_type_filter!r} matched 0 of "
            f"{total_parsed} parsed event(s) — possible typo?",
            stacklevel=2,
        )

    # ── Pass 2: HMAC chain verification (delegates entirely to spanforge) ───
    def _verify(events: list[Event], secret: str) -> ChainVerificationResult:
        """Call spanforge.verify_chain, returning a valid-empty result for 0 events."""
        if not events:
            return ChainVerificationResult(
                valid=True,
                first_tampered=None,
                gaps=[],
                tampered_count=0,
                tombstone_count=0,
                tombstone_event_ids=[],
            )
        return verify_chain(
            events,
            secret,
            key_map=opts.key_map,
            key_resolver=opts.key_resolver,
        )

    if opts.verify_hmac and org_secret:
        if opts.per_file_chain:
            # Verify each file as an independent chain (e.g. after log rotation)
            for fpath, fevents in per_file_events.items():
                report.per_file_chains[fpath] = _verify(fevents, org_secret)
            # Synthesise a backward-compat aggregate top-level chain result
            pfv = report.per_file_chains
            if pfv:
                report.chain = ChainVerificationResult(
                    valid=all(r.valid for r in pfv.values()),
                    first_tampered=next(
                        (r.first_tampered for r in pfv.values() if r.first_tampered), None
                    ),
                    gaps=[g for r in pfv.values() for g in r.gaps],
                    tampered_count=sum(r.tampered_count for r in pfv.values()),
                    tombstone_count=sum(r.tombstone_count for r in pfv.values()),
                    tombstone_event_ids=[
                        tid for r in pfv.values() for tid in r.tombstone_event_ids
                    ],
                )
        else:
            # Single chain across all files (default behaviour)
            report.chain = _verify(all_events, org_secret)

    # ── Determine overall pass/fail ─────────────────────────────────────────
    no_parse_errors = len(report.parse_errors) == 0
    no_schema_errors = len(report.schema_errors) == 0

    if report.chain is not None:
        chain_ok = report.chain.valid
    elif opts.strict and opts.verify_hmac:
        # strict mode: skipped chain check (no key available) is a failure
        chain_ok = False
    else:
        chain_ok = True

    report.passed = no_parse_errors and no_schema_errors and chain_ok
    report.duration_ms = (time.monotonic() - _t0) * 1000

    return report
