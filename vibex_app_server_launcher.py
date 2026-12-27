"""Vibex app-server entry point wrapper — sanitizes sys.path and cwd."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    # Remove cwd from sys.path to prevent source checkouts shadowing
    # the installed package.
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # Change cwd to the venv root so the app server never picks up
    # a source checkout's vibe/ directory via the filesystem.
    os.chdir(sys.prefix)

    from vibe.app_server.stdio import main as stdio_main
    stdio_main()


if __name__ == "__main__":
    main()
