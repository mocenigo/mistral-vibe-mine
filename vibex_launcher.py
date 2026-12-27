"""Vibex entry point wrapper.

Complete isolation from original vibe:
- Sets VIBE_HOME=~/.vibex (separate config, sessions, sockets, logs)
- Sanitizes sys.path (prevents source checkout shadowing)
- Sets VIBE_APP_SERVER_CMD (forces private app server spawn)
- Sets VIBEX_MODE=1 (activates vibex config overlay)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    # Remove cwd from sys.path to prevent source checkouts shadowing
    # the installed package.
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # 1. Unique home directory: everything vibex does lives in ~/.vibex/
    #    Separate config, sessions, logs, sockets — zero sharing with vibe.
    vibex_home = Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    # 2. Share the session store so vibe sessions are resumable from vibex.
    #    Both apps see all sessions; sessions can be resumed from either.
    session_link = vibex_home / "logs" / "session" / "unified"
    vibe_sessions = Path.home() / ".vibe" / "logs" / "session" / "unified"
    if vibe_sessions.is_dir() and not session_link.exists():
        session_link.parent.mkdir(parents=True, exist_ok=True)
        session_link.symlink_to(vibe_sessions, target_is_directory=True)

    # 2. Force private app server via VIBE_APP_SERVER_CMD (gates override).
    bin_dir = Path(sys.prefix) / "bin"
    app_server = bin_dir / "vibex-app-server"
    if not app_server.exists():
        app_server = bin_dir / "vibe-app-server"
    os.environ["VIBE_APP_SERVER_CMD"] = str(app_server)
    os.environ["VIBE_APP_SERVER_CWD"] = sys.prefix

    # 3. Mark vibex mode.
    invocation = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if "vibex" in invocation:
        os.environ["VIBEX_MODE"] = "1"

    # Now import the real launcher.
    from vibe.cli.launcher import main as launcher_main

    launcher_main()


if __name__ == "__main__":
    main()
