"""Config file loader for sf-validate.

Reads default option values from the first ``[tool.sf-validate]`` section
found by walking upward from the current working directory.  A standalone
``.sf-validate.toml`` file is also supported (its top-level keys map directly
to option names).  A user-level config at
``~/.config/sf-validate/config.toml`` is used as a final fallback.

Supported keys (all optional, mirror CLI flags without the leading ``--``)::

    [tool.sf-validate]
    format            = "text"   # "text" | "json" | "github" | "junit" | "sarif"
    no-color          = false
    strict            = false
    require-chain     = false
    validate-schema   = true     # set false to skip schema checks
    verify-hmac       = true     # set false to skip chain checks
    skip-parse-errors = false
    max-errors        = 100      # integer, or omit for no limit
    workers           = 4        # integer thread count, or omit for auto
    event-type        = []       # list of event_type strings to validate
    key-map           = ""       # "EVT01:secret1,EVT02:secret2"
    output            = ""       # path to write report file
"""

from __future__ import annotations

import tomllib
import warnings
from pathlib import Path
from typing import Any


def _find_config_file() -> Path | None:
    """Walk from cwd upward, checking for .sf-validate.toml then pyproject.toml."""
    current = Path.cwd()
    for ancestor in [current, *current.parents]:
        standalone = ancestor / ".sf-validate.toml"
        if standalone.is_file():
            return standalone
        pyproject = ancestor / "pyproject.toml"
        if pyproject.is_file():
            return pyproject
    user_cfg = Path.home() / ".config" / "sf-validate" / "config.toml"
    if user_cfg.is_file():
        return user_cfg
    return None


def load_config() -> dict[str, Any]:
    """Return effective sf-validate config dict, or ``{}`` if none is found.

    For ``pyproject.toml`` the ``[tool.sf-validate]`` table is returned.
    For ``.sf-validate.toml`` or the user config the top-level table is returned.
    """
    path = _find_config_file()
    if path is None:
        return {}
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except (FileNotFoundError, PermissionError, OSError) as exc:
        warnings.warn(
            f"sf-validate: could not read config file {path}: {exc}",
            stacklevel=2,
        )
        return {}
    except tomllib.TOMLDecodeError as exc:
        warnings.warn(
            f"sf-validate: ignoring malformed config file {path}: {exc}",
            stacklevel=2,
        )
        return {}

    if path.name == "pyproject.toml":
        return raw.get("tool", {}).get("sf-validate", {})  # type: ignore[no-any-return]
    return raw
