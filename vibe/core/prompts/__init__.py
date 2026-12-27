from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum, auto
from functools import lru_cache
from pathlib import Path

from vibe import VIBE_ROOT
from vibe.core.config.harness_files import get_harness_files_manager
from vibe.utils.io import read_safe

PROMPTS_DIR = VIBE_ROOT / "core" / "prompts"


class Prompt(StrEnum):
    @property
    def path(self) -> Path:
        return (PROMPTS_DIR / self.value).with_suffix(".md")

    def read(self) -> str:
        return read_safe(self.path).text.strip()


class SystemPrompt(Prompt):
    CLI = auto()
    CLI_AUTONOMOUS = auto()
    CLI_FREEHAND = auto()
    EXPLORE = auto()
    TESTS = auto()
    MINIMAL = auto()


class UtilityPrompt(Prompt):
    AGENTS_DOC = auto()
    DANGEROUS_DIRECTORY = auto()
    PROJECT_CONTEXT = auto()
    SESSION_TITLE = auto()
    TURN_SUMMARY = auto()
    VISION_DESCRIBE = auto()
    WORKTREE_NAME = auto()


class MissingPromptFileError(ValueError):
    def __init__(
        self,
        setting_name: str,
        prompt_id: str,
        builtin_ids: Iterable[str],
        custom_dirs: Iterable[Path],
        custom_ids: Iterable[str],
    ) -> None:
        builtin_hint = ", ".join('"' + i + '"' for i in builtin_ids)
        dirs_hint = " or ".join(str(d) for d in custom_dirs) or "<no prompt dirs>"
        custom_hint = ", ".join('"' + i + '"' for i in custom_ids) or "<none>"
        super().__init__(
            f"Invalid {setting_name} value: '{prompt_id}'. "
            f"Must be one of the available prompts ({builtin_hint}), "
            f"or correspond to a .md file in {dirs_hint} (available: {custom_hint})"
        )
        self.setting_name = setting_name
        self.prompt_id = prompt_id


def _validate_prompt_id(prompt_id: str, setting_name: str) -> None:
    if (
        not prompt_id
        or prompt_id in {".", ".."}
        or "/" in prompt_id
        or "\\" in prompt_id
    ):
        raise ValueError(
            f"Invalid {setting_name} value: '{prompt_id}' must be a bare filename "
            "without path separators"
        )


def load_prompt(
    prompt_id: str, *, setting_name: str, builtins: Mapping[str, Path]
) -> str:
    _validate_prompt_id(prompt_id, setting_name)
    mgr = get_harness_files_manager()
    custom_dirs = mgr.project_prompts_dirs + mgr.user_prompts_dirs
    for d in custom_dirs:
        path = (d / prompt_id).with_suffix(".md")
        if path.is_file():
            return read_safe(path).text.strip()

    builtin_path = builtins.get(prompt_id.lower())
    if builtin_path is not None:
        if builtin_path.is_file():
            return read_safe(builtin_path).text.strip()
        # The id is valid: the file Vibe ships with it is gone, e.g. the app
        # was updated or removed on disk while this process kept running.
        raise ValueError(
            f"Built-in {setting_name} '{prompt_id}' is missing from this Vibe "
            f"installation ({builtin_path}): the installation changed or is "
            "incomplete. Restart Vibe, or reinstall it if this persists."
        )

    custom_ids = sorted({p.stem for d in custom_dirs for p in d.glob("*.md")})
    raise MissingPromptFileError(
        setting_name, prompt_id, tuple(builtins), custom_dirs, custom_ids
    )


def load_harness_prompt(directory: Path) -> str | None:
    """Compose a harness directory's prompt: its files, in a fixed order.

    The harness (ADR 0026) is the directory of prompt files PPC manages.
    ``systemprompt.md`` is required for the harness to apply at all;
    ``tool_guidance.md`` and ``guardrails.md`` are appended when present and
    non-empty, so PPC edits to them reach the sessions that load the harness.
    """
    system = directory / "systemprompt.md"
    if not system.is_file():
        return None
    parts = [system.read_text(encoding="utf-8")]
    for extra in ("tool_guidance.md", "guardrails.md"):
        path = directory / extra
        if path.is_file():
            content = path.read_text(encoding="utf-8").strip()
            if content:
                parts.append(content)
    return "\n\n".join(parts)


def load_system_prompt(prompt_id: str) -> str:
    _validate_prompt_id(prompt_id, "system_prompt_id")

    import os

    # A harness directory overrides the built-in prompt. Two sources, in
    # order: VIBE_HARNESS_DIR (an H2 probe's candidate harness), then the
    # live harness under VIBE_HOME when running as Vibex. This is how the
    # PPC loop closes: /h2 init, load, reset and adopt change the live
    # harness, and the next session picks it up here.
    harness_dir = os.environ.get("VIBE_HARNESS_DIR", "")
    if not harness_dir and os.environ.get("VIBEX_MODE") == "1":
        from vibe.core.paths import VIBE_HOME

        harness_dir = str(VIBE_HOME.path / "harness")
    if harness_dir:
        composed = load_harness_prompt(Path(harness_dir))
        if composed is not None:
            return composed

    builtins: dict[str, Path] = {p.name.lower(): p.path for p in SystemPrompt}
    # Experiment variants may reference bundled .md files not in the enum.
    fallback = (PROMPTS_DIR / prompt_id).with_suffix(".md")
    if _is_bundled_file(fallback):
        builtins.setdefault(prompt_id.lower(), fallback)
    return load_prompt(prompt_id, setting_name="system_prompt_id", builtins=builtins)


# Every config build loads its prompt; files shipped with Vibe do not come and go.
@lru_cache(maxsize=64)
def _is_bundled_file(path: Path) -> bool:
    return path.is_file()


__all__ = [
    "PROMPTS_DIR",
    "MissingPromptFileError",
    "Prompt",
    "SystemPrompt",
    "UtilityPrompt",
    "load_prompt",
    "load_system_prompt",
]
