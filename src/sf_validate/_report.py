"""Output formatters for ValidationReport.

Five formats are supported:

  text          Human-readable terminal output (default).
  json          Machine-readable JSON for downstream tooling.
  github        GitHub Actions workflow commands (``::error file=...``).
  junit         JUnit XML for CI test dashboards.
  sarif         SARIF 2.1.0 for GitHub Code Scanning.

All five are new in sf-validate; spanforge's individual commands only produce
plain text for their single-concern output (schema-only or chain-only).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any, Literal

from sf_validate._color import BOLD, CYAN, DIM, GREEN, RED, RESET, YELLOW, c as _c
from sf_validate._validator import ValidationReport
from sf_validate._version import __version__ as _sf_version

OutputFormat = Literal["text", "json", "github", "junit", "sarif"]


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------


def _format_text(report: ValidationReport, color: bool = False) -> str:
    lines: list[str] = []
    header = f"sf-validate  (spanforge schema {report.schema_version} / {report.conformance_profile})"
    lines.append(_c(header, CYAN, enabled=color))
    lines.append(f"Files        : {len(report.files)}")
    lines.append(f"Events       : {report.total_events}")

    if report.parse_errors:
        lines.append(_c(f"Parse errors : {len(report.parse_errors)}", RED, BOLD, enabled=color))
        for pe in report.parse_errors:
            lines.append(_c(f"  {pe.filename}:{pe.lineno}  {pe.reason}", RED, enabled=color))

    if report.schema_errors:
        lines.append(_c(f"Schema errors: {len(report.schema_errors)}", RED, BOLD, enabled=color))
        for se in report.schema_errors:
            eid = se.event_id or "<no-id>"
            loc = f"{se.filename}:" if se.filename else ""
            lines.append(_c(f"  {loc}line {se.lineno}  [{eid}]  {se.field}: {se.message}", YELLOW, enabled=color))
    else:
        lines.append("Schema errors: 0")

    if report.per_file_chains:
        lines.append(f"Per-file chains ({len(report.per_file_chains)}):")
        for fpath, r in report.per_file_chains.items():
            status_txt = "PASS" if r.valid else "FAIL"
            status_col = GREEN if r.valid else RED
            status = _c(status_txt, status_col, enabled=color)
            lines.append(
                f"  {fpath}: {status} "
                f"(tampered={r.tampered_count}, gaps={len(r.gaps)})"
            )

    if report.chain is not None:
        chain = report.chain
        lines.append(f"Tampered     : {chain.tampered_count}")
        lines.append(f"Gaps         : {len(chain.gaps)}")
        if chain.tombstone_count:
            lines.append(f"Tombstones   : {chain.tombstone_count}")
        if chain.first_tampered:
            lines.append(f"First tampered event: {chain.first_tampered}")
        if chain.gaps:
            shown = chain.gaps[:10]
            lines.append(f"Gap event IDs: {', '.join(shown)}")
            if len(chain.gaps) > 10:
                lines.append(f"  ... and {len(chain.gaps) - 10} more")
    else:
        lines.append(_c("Chain check  : skipped (no signing key)", DIM, enabled=color))

    if report.duration_ms is not None:
        lines.append(_c(f"Duration     : {report.duration_ms:.1f} ms", DIM, enabled=color))

    lines.append("")
    result_word = "PASS" if report.passed else "FAIL"
    result_col = GREEN if report.passed else RED
    lines.append(f"Result       : {_c(result_word, result_col, BOLD, enabled=color)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# json
# ---------------------------------------------------------------------------


def _format_json(report: ValidationReport) -> str:
    chain_dict = None
    if report.chain is not None:
        c = report.chain
        chain_dict = {
            "valid": c.valid,
            "tampered_count": c.tampered_count,
            "first_tampered": c.first_tampered,
            "gaps": c.gaps,
            "tombstone_count": c.tombstone_count,
            "tombstone_event_ids": c.tombstone_event_ids,
        }

    per_file_chains_dict = {
        fpath: {
            "valid": r.valid,
            "tampered_count": r.tampered_count,
            "first_tampered": r.first_tampered,
            "gaps": r.gaps,
            "tombstone_count": r.tombstone_count,
            "tombstone_event_ids": r.tombstone_event_ids,
        }
        for fpath, r in report.per_file_chains.items()
    }

    doc = {
        "sf_validate_version": _sf_version,
        "schema_version": report.schema_version,
        "conformance_profile": report.conformance_profile,
        "files": report.files,
        "total_events": report.total_events,
        "passed": report.passed,
        "duration_ms": report.duration_ms,
        "parse_errors": [
            {"lineno": pe.lineno, "filename": pe.filename, "reason": pe.reason}
            for pe in report.parse_errors
        ],
        "schema_errors": [
            {
                "lineno": se.lineno,
                "filename": se.filename,
                "event_id": se.event_id,
                "field": se.field,
                "message": se.message,
            }
            for se in report.schema_errors
        ],
        "chain": chain_dict,
        "per_file_chains": per_file_chains_dict,
    }
    return json.dumps(doc, indent=2)


# ---------------------------------------------------------------------------
# github (GitHub Actions workflow commands)
# ---------------------------------------------------------------------------


def _format_github(report: ValidationReport) -> str:
    """Emit GitHub Actions ``::error`` / ``::notice`` annotations.

    See https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/workflow-commands-for-github-actions
    """
    lines: list[str] = []

    for pe in report.parse_errors:
        msg = _gha_escape(pe.reason)
        lines.append(f"::error file={pe.filename},line={pe.lineno}::Parse error: {msg}")

    for se in report.schema_errors:
        file_attr = f"file={se.filename}," if se.filename else ""
        msg = _gha_escape(se.message)
        eid = se.event_id or "no-id"
        lines.append(
            f"::error {file_attr}line={se.lineno}::"
            f"Schema [{eid}] {se.field}: {msg}"
        )

    if report.chain is not None and not report.chain.valid:
        c = report.chain
        if c.first_tampered:
            lines.append(
                f"::error ::Chain tampered — first tampered event_id: {c.first_tampered} "
                f"(total tampered: {c.tampered_count})"
            )
        for gap_id in c.gaps:
            lines.append(f"::error ::Chain gap detected at event_id: {gap_id}")

    if report.passed:
        lines.append(
            f"::notice ::sf-validate PASS — "
            f"{report.total_events} events, "
            f"{report.conformance_profile}"
        )
    else:
        lines.append(
            f"::error ::sf-validate FAIL — "
            f"parse_errors={len(report.parse_errors)}, "
            f"schema_errors={len(report.schema_errors)}, "
            f"chain_valid={report.chain.valid if report.chain else 'skipped'}"
        )

    return "\n".join(lines)


def _gha_escape(text: str) -> str:
    """Escape characters that break GitHub Actions workflow command values."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


# ---------------------------------------------------------------------------
# sarif
# ---------------------------------------------------------------------------


def _format_sarif(report: ValidationReport) -> str:
    """Render *report* as a SARIF 2.1.0 document for GitHub Code Scanning.

    See https://sarifweb.azurewebsites.net/ for the specification.
    """
    rules = [
        {
            "id": "SF0001",
            "name": "ParseError",
            "shortDescription": {"text": "JSONL line could not be deserialized"},
            "helpUri": "https://github.com/veerarag1973/sf-validate",
        },
        {
            "id": "SF0002",
            "name": "SchemaError",
            "shortDescription": {"text": "RFC-0001 schema validation failure"},
            "helpUri": "https://github.com/veerarag1973/sf-validate",
        },
        {
            "id": "SF0003",
            "name": "ChainError",
            "shortDescription": {"text": "HMAC chain tampered or contains gaps"},
            "helpUri": "https://github.com/veerarag1973/sf-validate",
        },
    ]

    results: list[dict[str, Any]] = []

    for pe in report.parse_errors:
        results.append(
            {
                "ruleId": "SF0001",
                "level": "error",
                "message": {"text": pe.reason},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": pe.filename},
                            "region": {"startLine": pe.lineno},
                        }
                    }
                ],
            }
        )

    for se in report.schema_errors:
        loc_entry: dict[str, Any] = {
            "physicalLocation": {
                "region": {"startLine": se.lineno},
            }
        }
        if se.filename:
            loc_entry["physicalLocation"]["artifactLocation"] = {"uri": se.filename}
        results.append(
            {
                "ruleId": "SF0002",
                "level": "error",
                "message": {"text": f"{se.field}: {se.message}"},
                "locations": [loc_entry],
            }
        )

    if report.chain is not None and not report.chain.valid:
        ch = report.chain
        results.append(
            {
                "ruleId": "SF0003",
                "level": "error",
                "message": {
                    "text": (
                        f"Chain tampered: {ch.tampered_count} events affected, "
                        f"{len(ch.gaps)} gap(s) detected"
                    )
                },
            }
        )

    sarif_doc = {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "sf-validate",
                        "version": _sf_version,
                        "informationUri": "https://github.com/veerarag1973/sf-validate",
                        "rules": rules,
                    }
                },
                "results": results,
                "invocations": [
                    {
                        "executionSuccessful": report.passed,
                        "exitCode": 0 if report.passed else 1,
                    }
                ],
            }
        ],
    }
    return json.dumps(sarif_doc, indent=2)


# ---------------------------------------------------------------------------
# junit
# ---------------------------------------------------------------------------


def _format_junit(report: ValidationReport) -> str:
    """Render *report* as JUnit XML (compatible with pytest / CI dashboards)."""
    failures = (
        len(report.parse_errors)
        + len(report.schema_errors)
        + (1 if report.chain is not None and not report.chain.valid else 0)
    )
    tests = max(failures, 1)  # always at least the summary testcase
    time_sec = f"{report.duration_ms / 1000:.3f}" if report.duration_ms is not None else "0"

    suite = ET.Element(
        "testsuite",
        name="sf-validate",
        tests=str(tests),
        failures=str(failures),
        errors="0",
        time=time_sec,
    )

    for pe in report.parse_errors:
        tc = ET.SubElement(
            suite, "testcase",
            name=f"parse:{pe.filename}:{pe.lineno}",
            classname="sf_validate",
        )
        ET.SubElement(
            tc, "failure", type="ParseError", message=pe.reason,
        ).text = f"filename={pe.filename} lineno={pe.lineno} reason={pe.reason}"

    for se in report.schema_errors:
        tc = ET.SubElement(
            suite, "testcase",
            name=f"schema:{se.filename}:{se.lineno}",
            classname="sf_validate",
        )
        summary = f"{se.field}: {se.message}"
        ET.SubElement(
            tc, "failure", type="SchemaError", message=summary,
        ).text = (
            f"filename={se.filename} lineno={se.lineno} "
            f"event_id={se.event_id} field={se.field} message={se.message}"
        )

    if report.chain is not None and not report.chain.valid:
        c = report.chain
        tc = ET.SubElement(
            suite, "testcase", name="chain:tampered", classname="sf_validate",
        )
        ET.SubElement(
            tc, "failure", type="ChainError",
            message=f"tampered_count={c.tampered_count} gaps={len(c.gaps)}",
        ).text = (
            f"first_tampered={c.first_tampered} "
            f"tampered_count={c.tampered_count} gaps={c.gaps}"
        )

    if failures == 0:
        ET.SubElement(
            suite, "testcase", name="compliance:summary", classname="sf_validate",
        )

    ET.indent(suite, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suite, encoding="unicode")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def format_report(report: ValidationReport, fmt: OutputFormat = "text", *, color: bool | None = None) -> str:
    """Render *report* in the requested *fmt*.

    Args:
        report: The :class:`~sf_validate.ValidationReport` to render.
        fmt:    One of ``"text"`` (default), ``"json"``, ``"github"``,
                ``"junit"``, or ``"sarif"``.
        color:  Whether to emit ANSI color codes in ``text`` format.
                ``None`` (default) = auto-detect from stdout TTY.
                ``True`` = force on.  ``False`` = force off.

    Returns:
        Formatted string ready to print to stdout.
    """
    if fmt == "json":
        return _format_json(report)
    if fmt == "github":
        return _format_github(report)
    if fmt == "junit":
        return _format_junit(report)
    if fmt == "sarif":
        return _format_sarif(report)
    # text
    from sf_validate._color import colors_enabled as _colors_enabled
    _color = color if color is not None else _colors_enabled()
    return _format_text(report, color=_color)
