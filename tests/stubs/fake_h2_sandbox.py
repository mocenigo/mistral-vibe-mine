from __future__ import annotations

from pathlib import Path


class FakeH2Sandbox:
    """Pass-through loop-test double; this provides no containment."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.closed = False

    async def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_seconds: float,
        artifact_dir: Path | None = None,
    ) -> tuple[str, str, int | None]:
        self.commands.append(list(command))
        from vibe.app_server._h2 import _run_headless_process

        return await _run_headless_process(
            command, cwd=cwd, env=env, timeout_seconds=timeout_seconds
        )

    async def aclose(self) -> None:
        self.closed = True
