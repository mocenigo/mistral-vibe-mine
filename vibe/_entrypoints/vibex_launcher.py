"""Vibex entry point wrapper.

Complete isolation from original vibe:
- Sets VIBE_HOME=~/.vibex (separate config, sessions, sockets, logs)
- Sanitizes sys.path (prevents source checkout shadowing)
- Sets VIBE_APP_SERVER_CMD (forces private app server spawn)
- Sets VIBEX_MODE=1 (activates vibex config overlay)
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def main() -> None:
    # Remove cwd from sys.path to prevent source checkouts shadowing
    # the installed package.
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # 1. Unique home directory: everything vibex does lives in ~/.vibex/
    vibex_home = Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    # 2. Force private app server via VIBE_APP_SERVER_CMD (gates override).
    bin_dir = Path(sys.prefix) / "bin"
    app_server = bin_dir / "vibex-app-server"
    if not app_server.exists():
        app_server = bin_dir / "vibe-app-server"
    os.environ["VIBE_APP_SERVER_CMD"] = str(app_server)
    os.environ["VIBE_APP_SERVER_CWD"] = sys.prefix

    # 3. Mark vibex mode. Exact match on the binary name — the same rule the
    # inner launcher documents — so renamed symlinks and unrelated scripts
    # don't accidentally trigger it.
    invocation = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if invocation in {"vibex", "vibex.exe"}:
        os.environ["VIBEX_MODE"] = "1"

    # Now import the real launcher.
    from vibe.cli.launcher import main as launcher_main

    launcher_main()


if __name__ == "__main__":
    main()
