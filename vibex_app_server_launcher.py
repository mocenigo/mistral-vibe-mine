"""Vibex app-server entry point wrapper — sanitizes sys.path before importing vibe."""

from __future__ import annotations

import sys


def main() -> None:
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized
    from vibe.app_server.stdio import main as stdio_main
    stdio_main()


if __name__ == "__main__":
    main()
