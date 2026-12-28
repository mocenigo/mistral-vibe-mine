from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


def _vibe_dir_name() -> str:
    """The local project directory name: .vibex when VIBEX_MODE=1, else .vibe."""
    import os

    return ".vibex" if os.environ.get("VIBEX_MODE") == "1" else ".vibe"


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def dedup_paths(paths: Iterable[Path]) -> list[Path]:
    """Resolve and dedup paths, preserving first-occurrence order."""
    resolved = [p.resolve() for p in paths]
    return [p for i, p in enumerate(resolved) if p not in resolved[:i]]


_AGENTS_DIR = Path(".agents")
_AGENTS_SKILLS_SUBDIR = _AGENTS_DIR / "skills"


@dataclass(frozen=True)
class LocalConfigDirs:
    """Local config directories discovered at a project root."""

    config_dirs: tuple[Path, ...] = ()
    tools: tuple[Path, ...] = ()
    skills: tuple[Path, ...] = ()
    plugins: tuple[Path, ...] = ()
    agents: tuple[Path, ...] = ()

    def __or__(self, other: LocalConfigDirs) -> LocalConfigDirs:
        return LocalConfigDirs(
            config_dirs=tuple(dedup_paths([*self.config_dirs, *other.config_dirs])),
            tools=tuple(dedup_paths([*self.tools, *other.tools])),
            skills=tuple(dedup_paths([*self.skills, *other.skills])),
            plugins=tuple(dedup_paths([*self.plugins, *other.plugins])),
            agents=tuple(dedup_paths([*self.agents, *other.agents])),
        )


def find_local_config_dirs(root: Path) -> LocalConfigDirs:
    """Inspect *root* for ``.vibe/`` or ``.vibex/`` and ``.agents/`` directories.

    Only the root itself is examined — no recursion into subdirectories.
    The Vibe directory name is resolved at call time, not import time.
    """
    resolved = root.resolve()
    config_dirs: list[Path] = []
    tools: list[Path] = []
    skills: list[Path] = []
    plugins: list[Path] = []
    agents: list[Path] = []

    vibe_dir = resolved / _vibe_dir_name()
    if _safe_is_dir(vibe_dir):
        has_content = False
        if _safe_is_dir(candidate := vibe_dir / "tools"):
            tools.append(candidate)
            has_content = True
        if _safe_is_dir(candidate := vibe_dir / "skills"):
            skills.append(candidate)
            has_content = True
        if _safe_is_dir(candidate := vibe_dir / "plugins"):
            plugins.append(candidate)
            has_content = True
        if _safe_is_dir(candidate := vibe_dir / "agents"):
            agents.append(candidate)
            has_content = True
        if (
            has_content
            or _safe_is_dir(vibe_dir / "prompts")
            or _safe_is_file(vibe_dir / "config.toml")
            or _safe_is_file(vibe_dir / "hooks.toml")
            or _safe_is_file(vibe_dir / "skills.toml")
        ):
            config_dirs.append(vibe_dir)

    agents_dir = resolved / _AGENTS_DIR
    if _safe_is_dir(agents_dir) and _safe_is_dir(
        candidate := resolved / _AGENTS_SKILLS_SUBDIR
    ):
        skills.append(candidate)
        config_dirs.append(agents_dir)

    return LocalConfigDirs(
        config_dirs=tuple(config_dirs),
        tools=tuple(tools),
        skills=tuple(skills),
        plugins=tuple(plugins),
        agents=tuple(agents),
    )
