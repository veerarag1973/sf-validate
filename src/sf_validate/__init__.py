"""sf-validate — SPANFORGE RFC-0001 compliance gate.

Combines per-event JSON schema validation and HMAC chain verification into a
single auditable pass suitable for CI pipelines.

All signing and schema logic is delegated to the spanforge 2.0.2 library;
sf-validate only adds the combined report, output formatters, and the
``sf-validate`` entry-point CLI.
"""

from sf_validate._version import __version__
from sf_validate._validator import ParseError, SchemaError, ValidateOptions, ValidationReport, validate_stream
from sf_validate._report import OutputFormat, format_report
from sf_validate._config import load_config

__all__ = [
    "__version__",
    "OutputFormat",
    "ParseError",
    "SchemaError",
    "ValidateOptions",
    "ValidationReport",
    "format_report",
    "load_config",
    "validate_stream",
]
