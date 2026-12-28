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
    # the installed package: empty entries, "." and anything resolving to
    # the working directory all mean "import from cwd".
    cwd = os.path.realpath(os.getcwd())
    sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != cwd]

    # 1. Unique home directory: everything vibex does lives in ~/.vibex/.
    # A pre-set VIBE_HOME is respected — the caller chose it.
    preset_home = os.environ.get("VIBE_HOME", "")
    vibex_home = Path(preset_home) if preset_home else Path.home() / ".vibex"
    vibex_home.mkdir(parents=True, exist_ok=True)
    os.environ["VIBE_HOME"] = str(vibex_home)

    # 2. Force private app server via VIBE_APP_SERVER_CMD (gates override),
    # unless the caller already chose one.
    bin_dir = Path(sys.prefix) / "bin"
    app_server = bin_dir / "vibex-app-server"
    if not app_server.exists():
        # Fallback: the plain app-server binary still runs as vibex —
        # VIBEX_MODE below is set unconditionally and the child inherits it.
        app_server = bin_dir / "vibe-app-server"
    os.environ.setdefault("VIBE_APP_SERVER_CMD", str(app_server))

    # 3. Mark vibex mode unconditionally: this launcher only ever runs as
    # vibex, however the binary was named, and the mode must reach every
    # child process (including the app-server fallback above).
    # VIBEX_ENTRYPOINT tells the inner launcher the mode came from a vibex
    # entry point, so it does not pop it as a leaked variable when this
    # binary was invoked under a different name.
    os.environ["VIBEX_MODE"] = "1"
    os.environ["VIBEX_ENTRYPOINT"] = "1"

    # Now import the real launcher.
    from vibe.cli.launcher import main as launcher_main

    launcher_main()


if __name__ == "__main__":
    main()
