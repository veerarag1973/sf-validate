"""ANSI color utilities for sf-validate terminal output.

Respects the ``NO_COLOR`` convention (https://no-color.org/) and the
``--no-color`` CLI flag / ``SF_VALIDATE_NO_COLOR`` environment variable.
"""

from __future__ import annotations

import os
import sys

# ── ANSI escape sequences ──────────────────────────────────────────────────
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"


def colors_enabled(force_off: bool = False) -> bool:
    """Return ``True`` if ANSI colors should be emitted to stdout.

    Priority (highest wins):

    1. ``force_off=True`` → always off.
    2. ``NO_COLOR`` environment variable set (any non-empty value) → off.
    3. ``SF_VALIDATE_NO_COLOR`` environment variable set → off.
    4. stdout is not a TTY (e.g. pipe, redirect) → off.
    5. Otherwise → on.
    """
    if force_off:
        return False
    if os.environ.get("NO_COLOR") or os.environ.get("SF_VALIDATE_NO_COLOR"):
        return False
    return getattr(sys.stdout, "isatty", lambda: False)()


def c(text: str, *codes: str, enabled: bool = True) -> str:
    """Wrap ``text`` with the given ANSI ``codes`` when ``enabled``.

    Example::

        c("PASS", GREEN, BOLD, enabled=use_color)
    """
    if not enabled or not codes:
        return text
    return "".join(codes) + text + RESET
