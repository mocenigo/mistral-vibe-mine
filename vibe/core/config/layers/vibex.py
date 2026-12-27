from __future__ import annotations

from pathlib import Path

from vibe.core.config.layers._base import BaseTomlConfigLayer


class VibexConfigLayer(BaseTomlConfigLayer):
    """Vibex-specific config overlay, read only when VIBEX_MODE=1.

    Reads ``~/.vibe/config_vibex.toml`` and sits above the user ``config.toml``
    in the layer stack. Vibex-specific keys (``vibex_level``, vibex prompt ids)
    live here so the original vibe never sees them.
    """

    NAME = "vibex-toml"

    def __init__(self, *, path: Path, name: str = NAME) -> None:
        super().__init__(name=name)
        self._path = path

    @property
    def _target_path(self) -> Path:
        return self._path

    async def _check_trust(self) -> bool:
        return True
