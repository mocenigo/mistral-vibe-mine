from __future__ import annotations

from pathlib import Path

from vibe.core.config.layers.user import UserConfigLayer


class VibexConfigLayer(UserConfigLayer):
    """Vibex-specific config overlay, read only when VIBEX_MODE=1.

    Reads ``~/.vibe/config_vibex.toml`` and sits above the user ``config.toml``
    in the layer stack. Vibex-specific keys (``vibex_level``, vibex prompt ids)
    live here so the original vibe never sees them.
    """

    NAME = "vibex-toml"

    def __init__(self, *, path: Path) -> None:
        super().__init__(path=path, name=self.NAME)
