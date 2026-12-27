"""Vibex ACP entry point wrapper — isolated home, sanitized sys.path."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def main() -> None:
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # Unique home: ~/.vibex (not ~/.vibe)
    vibex_home = Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    os.chdir(sys.prefix)

    # Vibex mode: without it the ACP process would run as plain vibe with a
    # ~/.vibex home — a different session store than the TUI's, and no
    # persistence levels.
    invocation = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if invocation in {"vibex-acp", "vibex-acp.exe"}:
        os.environ["VIBEX_MODE"] = "1"

    from vibe.acp.entrypoint import main as acp_main

    acp_main()


if __name__ == "__main__":
    main()
