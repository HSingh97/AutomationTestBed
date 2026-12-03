"""Send every print to the console immediately.

Jenkins captures stdout through a pipe. Python block-buffers that pipe, so a
long run looks idle until the process exits. Calling ``enable_flush`` once at
startup makes ``print`` use ``flush=True`` and turns on line buffering.
"""

from __future__ import annotations

import builtins
import sys


def enable_flush() -> None:
    """Flush stdout and stderr on every print. Safe to call more than once."""
    current = builtins.print
    if getattr(current, "_ubr_flush", False):
        return
    builtin_print = current

    def print(*args, **kwargs):  # noqa: A001
        kwargs.setdefault("flush", True)
        return builtin_print(*args, **kwargs)

    print._ubr_flush = True  # type: ignore[attr-defined]
    builtins.print = print
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(line_buffering=True)
        except (OSError, ValueError):
            pass
