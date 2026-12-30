from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

AUTO_THEME = "auto"
DEFAULT_THEME = AUTO_THEME
DEFAULT_LOG_LEVEL = "WARNING"

type AudioClient = Literal["mistral"]
THINKING_LEVELS: tuple[str, ...] = ("off", "low", "medium", "high", "xhigh", "max")

# Vibex mode levels — prompt variations only, separate from reasoning effort.
# PPC (harness optimization) is NOT a thinking level — it has its own /h2:*
# slash commands per ADR 0026.
VIBEX_LEVEL_PERSISTENT = "persistent"
VIBEX_LEVEL_FREEHAND = "persistent-freehand"
VIBEX_LEVELS: tuple[str, ...] = (VIBEX_LEVEL_PERSISTENT, VIBEX_LEVEL_FREEHAND)


def is_vibex_level(level: str) -> bool:
    """Whether a thinking picker value is a Vibex mode selector."""
    return level in VIBEX_LEVELS


# The effort each Vibex level mandates when the user has not overridden it.
VIBEX_LEVEL_DEFAULT_EFFORTS: dict[str, str] = {
    VIBEX_LEVEL_PERSISTENT: "high",
    VIBEX_LEVEL_FREEHAND: "medium",
}

# The config key holding each level's effort override ("" = the default).
VIBEX_LEVEL_EFFORT_KEYS: dict[str, str] = {
    VIBEX_LEVEL_PERSISTENT: "vibex_persistent_effort",
    VIBEX_LEVEL_FREEHAND: "vibex_freehand_effort",
}

# The system prompt each level selects.
VIBEX_LEVEL_PROMPTS: dict[str, str] = {
    VIBEX_LEVEL_PERSISTENT: "cli_autonomous",
    VIBEX_LEVEL_FREEHAND: "cli_freehand",
}


def append_vibex_levels(levels: list[str]) -> list[str]:
    """A picker's level list with the Vibex levels appended, unsorted inputs
    aside: the projection calls this in one place instead of three.
    """
    return [*levels, *(v for v in VIBEX_LEVELS if v not in levels)]


def vibex_effort_for(
    level: str,
    requested: str | None,
    stored: str,
    model_levels: list[str],
    model_thinking: str = "",
) -> str:
    """The effort a Vibex level runs at: the picker's ←→ choice first, then
    the stored override, then the level's default — clamped to the model's
    own levels, so an unsupported effort can never 400 a later call.
    """
    effort = (
        requested if requested is not None else stored
    ) or VIBEX_LEVEL_DEFAULT_EFFORTS[level]
    if model_levels and effort not in model_levels:
        effort = next(
            (
                candidate
                for candidate in (model_thinking, "high", "max", "low")
                if candidate in model_levels
            ),
            model_levels[0],
        )
    return effort


def cli_name() -> str:
    """The command the user runs this binary as: vibex in the fork, else vibe.

    For messages that tell the user what to type next (sign-in remedies,
    resume hints). Read at call time, not import time, so the value is right
    however the process was started.
    """
    import os

    return "vibex" if os.environ.get("VIBEX_MODE") == "1" else "vibe"


# Off, a standard level, or a level of a model's own that its `thinking_levels`
# lists: sent to the provider as written. The schema lists the standard ones.
type ThinkingLevel = Annotated[
    str, Field(pattern=r"\S", examples=list(THINKING_LEVELS))
]
# The levels a model offers when its config does not narrow them. xhigh is
# accepted everywhere but offered only by a model that lists it.
DEFAULT_THINKING_LEVELS: tuple[ThinkingLevel, ...] = (
    "off",
    "low",
    "medium",
    "high",
    "max",
)

type TranscriptionEncoding = Literal["pcm_s16le"]
type SpeechOutputFormat = Literal["pcm", "wav", "mp3", "flac", "opus"]
