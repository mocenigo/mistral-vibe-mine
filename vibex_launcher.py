"""Vibex entry point wrapper.

Sanitizes sys.path to prevent the current working directory from shadowing
the installed vibe package. Without this, running `vibex` from a directory
containing a `vibe/` folder (e.g. a source checkout) imports the local
source instead of the installed package.

This module is the console_script entry point. It must not import `vibe`
at module level — only after sys.path is sanitized.
"""

from __future__ import annotations

import sys


def main() -> None:
    # Remove cwd (empty string) and any path containing a `vibe/` directory
    # that isn't the installed package. This prevents source checkouts from
    # shadowing the installed package.
    sanitized = []
    for path in sys.path:
        if not path:
            # Empty string = cwd. Skip it.
            continue
        sanitized.append(path)
    sys.path[:] = sanitized

    # Now import the real launcher — it will resolve from site-packages.
    from vibe.cli.launcher import main as launcher_main

    launcher_main()


if __name__ == "__main__":
    main()
