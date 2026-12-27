"""Vibex ACP entry point wrapper — sanitizes sys.path before importing vibe."""

from __future__ import annotations

import sys


def main() -> None:
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized
    from vibe.acp.entrypoint import main as acp_main
    acp_main()


if __name__ == "__main__":
    main()
