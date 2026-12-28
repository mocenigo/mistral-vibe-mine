"""Vibex ACP entry point wrapper — isolated home, sanitized sys.path."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def main() -> None:
    # Remove cwd from sys.path: empty entries, "." and anything resolving to
    # the working directory all mean "import from cwd".
    cwd = os.path.realpath(os.getcwd())
    sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != cwd]

    # Unique home: ~/.vibex (not ~/.vibe); a pre-set VIBE_HOME is respected.
    preset_home = os.environ.get("VIBE_HOME", "")
    vibex_home = Path(preset_home) if preset_home else Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    os.chdir(sys.prefix)

    # Vibex mode unconditionally: this entry point only ever runs as vibex.
    # Without it the ACP process would run as plain vibe with a ~/.vibex home
    # — a different session store than the TUI's, and no persistence levels.
    os.environ["VIBEX_MODE"] = "1"

    from vibe.acp.entrypoint import main as acp_main

    acp_main()


if __name__ == "__main__":
    main()
