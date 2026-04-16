"""CLI entry point for sf-validate.

Usage:
    sf-validate --input PATTERN [options]

The CLI delegates all heavy lifting to :func:`sf_validate.validate_stream`
(which in turn calls ``spanforge.validate_event`` and ``spanforge.verify_chain``).
The only logic here is argument parsing, key resolution, and printing the report.

Exit codes follow the spanforge convention used in ``_cmd_audit_verify``:
  0  — all checks passed
  1  — validation failures (schema errors, chain tampered, gaps)
  2  — usage / configuration error (missing key when required, no files matched)
"""

from __future__ import annotations

import argparse
import glob as _glob
import os
import sys
import tempfile
import time as _time
from pathlib import Path
from typing import Any

import spanforge
from spanforge import DeserializationError as _DeserializationError

try:
    import watchdog  # noqa: F401 — presence-check only; real imports are inside _watch_loop_watchdog
    _HAS_WATCHDOG: bool = True
except ImportError:
    _HAS_WATCHDOG = False

from sf_validate._color import BOLD, CYAN, DIM, GREEN, RED, c, colors_enabled
from sf_validate._config import load_config
from sf_validate._report import format_report
from sf_validate._validator import ValidateOptions, ValidationReport, validate_stream
from sf_validate._version import __version__ as _sf_version

# ---------------------------------------------------------------------------
# Shell completion scripts
# ---------------------------------------------------------------------------

_BASH_COMPLETION = """\
_sf_validate_complete() {
    local cur prev opts
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    local opts='--input --key --key-file --require-chain --no-schema --no-chain \
--skip-parse-errors --format --key-map --output --strict --per-file-chain \
--max-errors --event-type --workers -v --verbose -q --quiet --no-color \
--watch --watch-interval --version --generate-completion'
    case "${prev}" in
        --format)
            COMPREPLY=( $(compgen -W "text json github junit sarif" -- "${cur}") )
            return 0 ;;
        --generate-completion)
            COMPREPLY=( $(compgen -W "bash zsh fish" -- "${cur}") )
            return 0 ;;
        --input|--output|--key-file)
            COMPREPLY=( $(compgen -f -- "${cur}") )
            return 0 ;;
    esac
    COMPREPLY=( $(compgen -W "${opts}" -- "${cur}") )
    return 0
}
complete -F _sf_validate_complete sf-validate
"""

_ZSH_COMPLETION = """\
#compdef sf-validate

_sf_validate() {
    local -a opts
    opts=(
        '--input[Path, glob, or - for stdin]:pattern:_files'
        '--key[HMAC signing key]:secret:'
        '--key-file[Read key from file]:file:_files'
        '--require-chain[Exit 2 if no signing key]'
        '--no-schema[Skip JSON schema validation]'
        '--no-chain[Skip HMAC chain verification]'
        '--skip-parse-errors[Treat malformed lines as errors]'
        '--format[Output format]:format:(text json github junit sarif)'
        '--key-map[Key rotation pairs]:pairs:'
        '--output[Write report to file]:file:_files'
        '--strict[Treat skipped chain check as failure]'
        '--per-file-chain[Verify each file as independent chain]'
        '--max-errors[Stop after N errors]:count:'
        '--event-type[Event types to validate]:types:'
        '--workers[Parallel file-reading threads]:count:'
        '-v[Show matched file list]'
        '--verbose[Show matched file list]'
        '-q[One-line PASS/FAIL summary]'
        '--quiet[One-line PASS/FAIL summary]'
        '--no-color[Disable ANSI color output]'
        '--watch[Re-validate on file change]'
        '--watch-interval[Watch polling interval in seconds]:seconds:'
        '--version[Show version and exit]'
        '--generate-completion[Print shell completion script]:shell:(bash zsh fish)'
    )
    _arguments -s "${opts[@]}"
}

_sf_validate
"""

_FISH_COMPLETION = """\
# Fish shell completions for sf-validate
complete -c sf-validate -l input -d 'Path, glob, or - for stdin' -r
complete -c sf-validate -l key -d 'HMAC signing key (prefer --key-file)' -r
complete -c sf-validate -l key-file -d 'Read signing key from file' -r -F
complete -c sf-validate -l require-chain -d 'Exit 2 if no signing key available'
complete -c sf-validate -l no-schema -d 'Skip JSON schema validation'
complete -c sf-validate -l no-chain -d 'Skip HMAC chain verification'
complete -c sf-validate -l skip-parse-errors -d 'Treat malformed lines as errors'
complete -c sf-validate -l format -d 'Output format' -r -a 'text json github junit sarif'
complete -c sf-validate -l key-map -d 'Key rotation pairs' -r
complete -c sf-validate -l output -d 'Write report to file' -r -F
complete -c sf-validate -l strict -d 'Treat skipped chain check as failure'
complete -c sf-validate -l per-file-chain -d 'Verify each file as independent chain'
complete -c sf-validate -l max-errors -d 'Stop after N total errors' -r
complete -c sf-validate -l event-type -d 'Comma-separated event types to validate' -r
complete -c sf-validate -l workers -d 'Parallel file-reading threads' -r
complete -c sf-validate -s v -l verbose -d 'Show matched file list before report'
complete -c sf-validate -s q -l quiet -d 'One-line PASS/FAIL summary'
complete -c sf-validate -l no-color -d 'Disable ANSI color output'
complete -c sf-validate -l watch -d 'Re-validate whenever files change'
complete -c sf-validate -l watch-interval -d 'Watch polling interval in seconds' -r
complete -c sf-validate -l version -d 'Show version and exit'
complete -c sf-validate -l generate-completion -d 'Print completion script for shell' -r -a 'bash zsh fish'
"""

_COMPLETIONS: dict[str, str] = {
    "bash": _BASH_COMPLETION,
    "zsh": _ZSH_COMPLETION,
    "fish": _FISH_COMPLETION,
}


def _print_completion(shell: str) -> None:
    """Print the shell completion script for *shell* to stdout."""
    print(_COMPLETIONS[shell], end="")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sf-validate",
        description=(
            "SPANFORGE RFC-0001 compliance gate.\n\n"
            "Validates a JSONL event stream against the RFC-0001 schema and "
            "verifies every HMAC signature and prev_id chain link.\n\n"
            f"Uses spanforge {spanforge.__version__} — "
            f"schema {spanforge.SCHEMA_VERSION} / {spanforge.CONFORMANCE_PROFILE}."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--input",
        required=True,
        metavar="PATTERN",
        help=(
            "Path to a JSONL file or glob pattern "
            "(e.g. 'audit-*.jsonl', 'logs/**/*.jsonl').  "
            "Comma-separate multiple patterns."
        ),
    )
    parser.add_argument(
        "--key",
        default=None,
        metavar="SECRET",
        help=(
            "HMAC signing key for chain verification.  "
            "Defaults to $SPANFORGE_SIGNING_KEY.  "
            "Omit to skip chain verification.  "
            "WARNING: visible in process listings — prefer $SPANFORGE_SIGNING_KEY "
            "or --key-file for production use."
        ),
    )
    parser.add_argument(
        "--key-file",
        dest="key_file",
        default=None,
        metavar="PATH",
        help=(
            "Read the HMAC signing key from PATH (one line, trailing whitespace stripped).  "
            "Safer than --key because the secret is never exposed in process listings."
        ),
    )
    parser.add_argument(
        "--require-chain",
        dest="require_chain",
        action="store_true",
        default=False,
        help="Fail with exit code 2 if no signing key is available.",
    )
    parser.add_argument(
        "--no-schema",
        dest="validate_schema",
        action="store_false",
        default=True,
        help="Skip per-event JSON schema validation.",
    )
    parser.add_argument(
        "--no-chain",
        dest="verify_hmac",
        action="store_false",
        default=True,
        help="Skip HMAC chain verification.",
    )
    parser.add_argument(
        "--skip-parse-errors",
        dest="skip_parse_errors",
        action="store_true",
        default=False,
        help="Treat malformed lines as parse errors instead of aborting.",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json", "github", "junit", "sarif"],
        default="text",
        metavar="FORMAT",
        help=(
            "Output format: 'text' (default), 'json' (machine-readable), "
            "'github' (GitHub Actions ::error:: annotations), "
            "'junit' (JUnit XML for CI dashboards), "
            "or 'sarif' (SARIF 2.1.0 for GitHub Code Scanning)."
        ),
    )
    parser.add_argument(
        "--key-map",
        dest="key_map",
        default=None,
        metavar="PAIRS",
        help=(
            "Comma-separated EVENT_ID:SECRET pairs for key-rotation verification. "
            "Example: 'EVT01:new-key,EVT02:newer-key'."
        ),
    )
    parser.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="Write the formatted report to FILE in addition to stdout.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        default=False,
        help=(
            "Fail (exit 1) if the chain check is skipped because no signing key "
            "is available.  Has no effect when --no-chain is set."
        ),
    )
    parser.add_argument(
        "--per-file-chain",
        dest="per_file_chain",
        action="store_true",
        default=False,
        help=(
            "Verify each matched file as an independent HMAC chain.  "
            "Use for log-rotated files where each file is its own chain."
        ),
    )
    parser.add_argument(
        "--max-errors",
        dest="max_errors",
        type=int,
        default=None,
        metavar="N",
        help="Stop collecting errors and exit 1 once N total errors have been found.",
    )
    parser.add_argument(
        "--event-type",
        dest="event_type",
        default=None,
        metavar="TYPES",
        help=(
            "Comma-separated event types to validate.  "
            "Other event types are counted but not schema-validated or chain-verified. "
            "Example: 'llm.trace.span.completed,llm.audit.chain.tampered'."
        ),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Number of parallel file-reading threads (default: auto).  "
            "Useful when validating many large JSONL files via a glob pattern."
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=False,
        help="Show the expanded list of matched files before the report.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=False,
        help="Print only a one-line PASS/FAIL summary and suppress all error details.",
    )
    parser.add_argument(
        "--no-color",
        dest="no_color",
        action="store_true",
        default=False,
        help=(
            "Disable ANSI color output.  "
            "Also respected via NO_COLOR or SF_VALIDATE_NO_COLOR environment variables."
        ),
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        default=False,
        help=(
            "Re-validate whenever matched files change.  "
            "Polls at the interval set by --watch-interval.  "
            "Press Ctrl+C to stop.  Cannot be combined with --input -."
        ),
    )
    parser.add_argument(
        "--watch-interval",
        dest="watch_interval",
        type=float,
        default=1.0,
        metavar="SECONDS",
        help="Polling interval in seconds for --watch mode (default: 1.0).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"sf-validate {_sf_version}  (spanforge {spanforge.__version__})",
    )
    parser.add_argument(
        "--generate-completion",
        dest="generate_completion",
        choices=["bash", "zsh", "fish"],
        default=None,
        metavar="SHELL",
        help=(
            "Print a shell completion script for SHELL (bash, zsh, or fish) to stdout "
            "and exit.  Source the output to enable tab-completion.  "
            "Example: eval \"$(sf-validate --generate-completion bash)\""
        ),
    )
    return parser


# ---------------------------------------------------------------------------
# Config-file ↔ argparse bridge
# ---------------------------------------------------------------------------


def _apply_config(parser: argparse.ArgumentParser, config: dict[str, Any]) -> None:
    """Apply config file values as argparse defaults (CLI flags always override)."""
    defaults: dict[str, Any] = {}

    def _bool(v: object) -> bool:
        """Convert a config value to bool, handling string representations."""
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            if v.lower() in ("true", "yes", "1", "on"):
                return True
            if v.lower() in ("false", "no", "0", "off", ""):
                return False
            raise ValueError(f"Cannot convert {v!r} to bool")
        return bool(v)

    def _int(v: object) -> int:
        return int(str(v))

    _str = str

    mapping: list[tuple[str, str, Any]] = [
        ("format",            "format",           _str),
        ("no-color",          "no_color",          _bool),
        ("strict",            "strict",            _bool),
        ("require-chain",     "require_chain",     _bool),
        ("validate-schema",   "validate_schema",   _bool),
        ("verify-hmac",       "verify_hmac",       _bool),
        ("skip-parse-errors", "skip_parse_errors", _bool),
        ("max-errors",        "max_errors",        _int),
        ("workers",           "workers",           _int),
        ("key-map",           "key_map",           _str),
        ("output",            "output",            _str),
    ]
    for cfg_key, dest, transform in mapping:
        if cfg_key in config:
            try:
                defaults[dest] = transform(config[cfg_key])
            except (TypeError, ValueError):
                pass  # ignore bad config values; CLI defaults remain

    # event-type may be a list or a comma-separated string in config
    if "event-type" in config:
        val = config["event-type"]
        if isinstance(val, list):
            defaults["event_type"] = ",".join(str(t) for t in val)
        elif val:
            defaults["event_type"] = str(val)

    if defaults:
        parser.set_defaults(**defaults)


# ---------------------------------------------------------------------------
# Output rendering (applies --verbose / --quiet)
# ---------------------------------------------------------------------------


def _render_output(
    report: ValidationReport,
    args: argparse.Namespace,
    use_color: bool,
) -> str:
    """Format the report, applying --quiet / --verbose modifiers."""
    if args.quiet:
        n_errors = len(report.schema_errors) + len(report.parse_errors)
        chain_fail = report.chain is not None and not report.chain.valid
        if report.passed:
            summary = f"PASS  {report.total_events} events  {len(report.files)} files"
            return c(summary, GREEN, BOLD, enabled=use_color)
        else:
            extra = "  chain-tampered" if chain_fail else ""
            summary = f"FAIL  {n_errors} errors  {report.total_events} events{extra}"
            return c(summary, RED, BOLD, enabled=use_color)

    rendered = format_report(report, fmt=args.format, color=use_color)

    if args.verbose:
        heading = c(f"Matched {len(report.files)} file(s):", CYAN, enabled=use_color)
        file_list = "\n".join(
            f"  {c(f, DIM, enabled=use_color)}" for f in report.files
        )
        rendered = f"{heading}\n{file_list}\n\n{rendered}"

    return rendered


# ---------------------------------------------------------------------------
# Watch mode
# ---------------------------------------------------------------------------


def _get_pattern_mtimes(pattern: str) -> dict[str, float]:
    """Return a {path: mtime} dict for all files matching *pattern*."""
    mtimes: dict[str, float] = {}
    for part in pattern.split(","):
        for fpath in _glob.glob(part.strip(), recursive=True):
            try:
                mtimes[fpath] = os.stat(fpath).st_mtime
            except OSError:
                mtimes[fpath] = 0.0
    return mtimes


def _now() -> str:
    """Return current local time as HH:MM:SS."""
    t = _time.localtime()
    return f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}"


def _watch_loop_polling(
    args: argparse.Namespace,
    options: ValidateOptions,
    use_color: bool,
) -> None:
    """mtime-polling watch (no extra dependencies)."""
    last_mtimes: dict[str, float] = {}
    interval: float = getattr(args, "watch_interval", 1.0)

    print(
        c(f"Watching {args.input!r} — press Ctrl+C to stop", CYAN, enabled=use_color),
        flush=True,
    )

    try:
        while True:
            current_mtimes = _get_pattern_mtimes(args.input)
            if current_mtimes != last_mtimes:
                last_mtimes = current_mtimes
                if not current_mtimes:
                    print(
                        c(f"[{_now()}] No files matched — waiting...", DIM, enabled=use_color),
                        flush=True,
                    )
                else:
                    print(
                        c(f"\n[{_now()}] Files changed — re-validating...", CYAN, enabled=use_color),
                        flush=True,
                    )
                    try:
                        report = validate_stream(args.input, options)
                        output = _render_output(report, args, use_color)
                        print(output, flush=True)
                        if args.output:
                            Path(args.output).write_text(
                                format_report(report, fmt=args.format, color=False),
                                encoding="utf-8",
                            )
                    except (FileNotFoundError, OSError, ValueError) as exc:
                        print(f"error: {exc}", file=sys.stderr, flush=True)
            _time.sleep(interval)
    except KeyboardInterrupt:
        print(c("\nWatch stopped.", DIM, enabled=use_color), flush=True)


def _watch_loop_watchdog(
    args: argparse.Namespace,
    options: ValidateOptions,
    use_color: bool,
) -> None:
    """Watchdog-based watch (inotify/FSEvents/ReadDirectoryChanges)."""
    import threading
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEvent, FileSystemEventHandler

    _changed = threading.Event()
    _changed.set()  # trigger initial validation immediately

    class _Handler(FileSystemEventHandler):
        def on_any_event(self, event: FileSystemEvent) -> None:
            _changed.set()

    observer = Observer()
    _watched_dirs: set[str] = set()

    def _schedule_dirs() -> None:
        for part in args.input.split(","):
            for fpath in _glob.glob(part.strip(), recursive=True):
                d = str(Path(fpath).parent.resolve())
                if d not in _watched_dirs:
                    observer.schedule(_Handler(), d, recursive=False)
                    _watched_dirs.add(d)
        if not _watched_dirs:
            cwd = str(Path.cwd())
            if cwd not in _watched_dirs:
                observer.schedule(_Handler(), cwd, recursive=True)
                _watched_dirs.add(cwd)

    _schedule_dirs()
    observer.start()
    print(
        c(f"Watching {args.input!r} (watchdog) — press Ctrl+C to stop", CYAN, enabled=use_color),
        flush=True,
    )

    try:
        while True:
            _changed.wait(timeout=5.0)
            if _changed.is_set():
                _changed.clear()
                _schedule_dirs()
                print(
                    c(f"\n[{_now()}] Change detected — re-validating...", CYAN, enabled=use_color),
                    flush=True,
                )
                try:
                    report = validate_stream(args.input, options)
                    output = _render_output(report, args, use_color)
                    print(output, flush=True)
                    if args.output:
                        Path(args.output).write_text(
                            format_report(report, fmt=args.format, color=False),
                            encoding="utf-8",
                        )
                except (FileNotFoundError, OSError, ValueError) as exc:
                    print(f"error: {exc}", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        observer.stop()
        observer.join()
        print(c("\nWatch stopped.", DIM, enabled=use_color), flush=True)


def _watch_loop(
    args: argparse.Namespace,
    options: ValidateOptions,
    use_color: bool,
) -> None:
    """Re-validate whenever matched files change.

    Uses watchdog (inotify/FSEvents/ReadDirectoryChanges) when installed for
    near-instant detection, falling back to mtime polling otherwise.
    Install ``sf-validate[watch]`` to get watchdog support.
    """
    if _HAS_WATCHDOG:
        _watch_loop_watchdog(args, options, use_color)
    else:
        _watch_loop_polling(args, options, use_color)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    """CLI entry point — delegates to :func:`validate_stream` and prints report."""
    # Fast path: --generate-completion does not require --input, so we must
    # intercept it before argparse validates required arguments.
    _argv = list(argv) if argv is not None else sys.argv[1:]
    if "--generate-completion" in _argv:
        try:
            idx = _argv.index("--generate-completion")
            shell = _argv[idx + 1] if idx + 1 < len(_argv) else ""
            if shell in _COMPLETIONS:
                _print_completion(shell)
                sys.exit(0)
        except IndexError:
            pass  # fall through; argparse will report the error

    # Load config file defaults; CLI flags parsed next will override these.
    config = load_config()
    parser = _build_parser()
    _apply_config(parser, config)
    args = parser.parse_args(argv)

    # --generate-completion: print script and exit immediately, before any validation.
    if args.generate_completion:
        _print_completion(args.generate_completion)
        sys.exit(0)

    # Determine color output
    use_color = colors_enabled(force_off=args.no_color)

    # Resolve signing key: --key-file > --key > env
    org_secret: str | None = None
    if getattr(args, "key_file", None):
        try:
            org_secret = Path(args.key_file).read_text(encoding="utf-8").strip() or None
        except OSError as exc:
            print(f"error: could not read --key-file: {exc}", file=sys.stderr)
            sys.exit(2)
    if not org_secret:
        org_secret = args.key or os.environ.get("SPANFORGE_SIGNING_KEY") or None

    if args.require_chain and not org_secret:
        print(
            "error: --require-chain is set but no signing key was provided.\n"
            "Pass --key or set SPANFORGE_SIGNING_KEY.",
            file=sys.stderr,
        )
        sys.exit(2)

    # Validate --max-errors
    if args.max_errors is not None and args.max_errors < 1:
        print("error: --max-errors must be >= 1", file=sys.stderr)
        sys.exit(2)

    # Parse --key-map pairs
    key_map: dict[str, str] | None = None
    if args.key_map:
        pairs = args.key_map.split(",")
        if not all(":" in p for p in pairs):
            print(
                "error: --key-map: each pair must contain a colon (EVENT_ID:SECRET)",
                file=sys.stderr,
            )
            sys.exit(2)
        try:
            key_map = dict(pair.split(":", 1) for pair in pairs)
        except ValueError as exc:
            print(f"error: --key-map parse error: {exc}", file=sys.stderr)
            sys.exit(2)

    # Parse --event-type list
    event_type_filter: list[str] | None = None
    if args.event_type:
        event_type_filter = [t.strip() for t in args.event_type.split(",") if t.strip()]

    options = ValidateOptions(
        org_secret=org_secret,
        key_map=key_map,
        require_chain=args.require_chain,
        validate_schema=args.validate_schema,
        verify_hmac=args.verify_hmac,
        per_file_chain=args.per_file_chain,
        skip_parse_errors=args.skip_parse_errors,
        max_errors=args.max_errors,
        event_type_filter=event_type_filter,
        strict=args.strict,
        workers=args.workers,
    )

    # Watch mode — loops until Ctrl+C
    if args.watch:
        if args.input == "-":
            print("error: --watch cannot be combined with --input -", file=sys.stderr)
            sys.exit(2)
        _watch_loop(args, options, use_color)
        return

    # Handle stdin (--input -)
    input_pattern = args.input
    _tmp_file: str | None = None
    if input_pattern == "-":
        _tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".jsonl", delete=False, encoding="utf-8"
        )
        _tmp.write(sys.stdin.read())
        _tmp.close()
        _tmp_file = _tmp.name
        input_pattern = _tmp_file

    try:
        report = validate_stream(input_pattern, options)
        if _tmp_file is not None:
            report.files = ["<stdin>"]
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    except _DeserializationError as exc:
        # skip_parse_errors=False: deserialization failure is a validation failure.
        if args.verbose:
            import traceback
            traceback.print_exc(file=sys.stderr)
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    except (OSError, PermissionError, RuntimeError) as exc:
        if args.verbose:
            import traceback
            traceback.print_exc(file=sys.stderr)
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    finally:
        if _tmp_file is not None:
            try:
                os.unlink(_tmp_file)
            except OSError:
                pass

    output = _render_output(report, args, use_color)
    print(output)

    if args.output:
        try:
            # Always write the --output file without color codes
            file_output = format_report(report, fmt=args.format, color=False)
            Path(args.output).write_text(file_output, encoding="utf-8")
        except OSError as exc:
            print(f"error: could not write --output file: {exc}", file=sys.stderr)
            sys.exit(2)

    sys.exit(0 if report.passed else 1)


if __name__ == "__main__":
    main()
