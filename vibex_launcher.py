"""Vibex entry point wrapper.

Sanitizes sys.path to prevent the current working directory from shadowing
the installed vibe package. Also sets VIBE_APP_SERVER_CMD to force a private
app server (the Rust gates treat VIBE_APP_SERVER_CMD as an override that
prevents connecting to a shared server).

This module is the console_script entry point. It must not import `vibe`
at module level — only after sys.path is sanitized.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    # Remove cwd (empty string) from sys.path to prevent source checkouts
    # from shadowing the installed package.
    sanitized = [p for p in sys.path if p]
    sys.path[:] = sanitized

    # Force a private app server. The Rust gates treat VIBE_APP_SERVER_CMD
    # as an override that prevents connecting to a shared server. Without
    # this, vibex running alongside original vibe connects to vibe's server
    # (which lacks vibex-specific RPCs like h2/*).
    # sys.prefix points to the venv root; bin/ is a sibling of lib/.
    bin_dir = Path(sys.prefix) / "bin"
    app_server = bin_dir / "vibex-app-server"
    if not app_server.exists():
        app_server = bin_dir / "vibe-app-server"
    os.environ["VIBE_APP_SERVER_CMD"] = str(app_server)
    # Force a neutral cwd for the app server so it never imports from
    # a source checkout directory.
    os.environ["VIBE_APP_SERVER_CWD"] = sys.prefix

    # Set VIBEX_MODE so the app server loads config_vibex.toml overlay.
    invocation = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    if "vibex" in invocation:
        os.environ["VIBEX_MODE"] = "1"

    # Now import the real launcher — it will resolve from site-packages.
    from vibe.cli.launcher import main as launcher_main

    launcher_main()


if __name__ == "__main__":
    main()
