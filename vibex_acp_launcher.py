"""Vibex ACP entry point wrapper — isolated home, sanitized sys.path."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # Unique home: ~/.vibex (not ~/.vibe)
    vibex_home = Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    os.chdir(sys.prefix)
    from vibe.acp.entrypoint import main as acp_main
    acp_main()


if __name__ == "__main__":
    main()
