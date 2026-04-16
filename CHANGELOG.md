# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.0] - 2026-04-16

### Changed

- Bumped to stable 1.0.0 release.
- `--max-errors` now rejects values less than 1 with a clear error message.
- `--key-map` now rejects malformed pairs missing a colon instead of silently ignoring them.

### Fixed

- README sample output corrected (`Events : 1204`).

## [0.1.0] - 2026-04-15

### Added

- `sf-validate` CLI entry point wrapping spanforge 2.0.2.
- `validate_stream()` — combined RFC-0001 schema + HMAC chain verification in a single pass.
- Five output formats: `text`, `json`, `github` (GitHub Actions annotations), `junit`, `sarif` (SARIF 2.1.0).
- **Colored terminal output** with `NO_COLOR` / `SF_VALIDATE_NO_COLOR` / `--no-color` support.
- **`--verbose` / `-v`** — show expanded list of matched files before the report.
- **`--quiet` / `-q`** — print only a one-line PASS/FAIL summary.
- **`--watch`** — re-validates on file change; polling-based, no external dependencies.
- **`--watch-interval`** — configurable polling interval (default 1.0 s).
- **Stdin support** — `--input -` reads from standard input.
- **Config file** — reads defaults from `[tool.sf-validate]` in `pyproject.toml` or
  `.sf-validate.toml`; user fallback at `~/.config/sf-validate/config.toml`.
- **`--workers N`** — parallel file-reading via `ThreadPoolExecutor` for glob workloads.
- `--key-file` flag for secure key supply without shell history exposure.
- `--key-map` for HMAC key-rotation scenarios.
- `--per-file-chain` for log-rotated files.
- `--strict` mode treats skipped chain checks as failures.
- `--max-errors N` for early-exit on large log files.
- `--event-type` filter for selective validation.
- `--output FILE` to persist the report alongside stdout.
- Pre-commit hook definition in `.pre-commit-hooks.yaml`.
- PEP 561 `py.typed` marker for downstream type-checkers.
- `load_config()` exported from the public package API.

[Unreleased]: https://github.com/veerarag1973/sf-validate/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/veerarag1973/sf-validate/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/veerarag1973/sf-validate/releases/tag/v0.1.0
