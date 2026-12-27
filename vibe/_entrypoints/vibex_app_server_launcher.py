"""Vibex app-server entry point wrapper — isolated home, sanitized sys.path."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def main() -> None:
    # Remove cwd from sys.path.
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # Unique home: ~/.vibex (not ~/.vibe)
    vibex_home = Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    # Neutral cwd.
    os.chdir(sys.prefix)

    # Vibex mode: the TUI parent usually passes it in the environment, but a
    # directly spawned server (editor integration, manual stdio run) must not
    # silently degrade to plain-vibe behavior with a ~/.vibex home.
    invocation = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if invocation in {"vibex-app-server", "vibex-app-server.exe"}:
        os.environ["VIBEX_MODE"] = "1"

    from vibe.app_server.stdio import main as stdio_main

    stdio_main()


if __name__ == "__main__":
    main()
