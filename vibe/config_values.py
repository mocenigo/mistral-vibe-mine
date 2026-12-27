from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

AUTO_THEME = "auto"
DEFAULT_THEME = AUTO_THEME
DEFAULT_LOG_LEVEL = "WARNING"

type AudioClient = Literal["mistral"]
THINKING_LEVELS: tuple[str, ...] = ("off", "low", "medium", "high", "xhigh", "max")

# Persistence levels — prompt variations only, separate from reasoning effort.
# PPC (harness optimization) is NOT a thinking level — it has its own /h2:*
# slash commands per ADR 0026.
PERSISTENCE_LEVEL_PERSISTENT = "persistent"
PERSISTENCE_LEVEL_FREEHAND = "persistent-freehand"
PERSISTENCE_LEVELS: tuple[str, ...] = (
    PERSISTENCE_LEVEL_PERSISTENT,
    PERSISTENCE_LEVEL_FREEHAND,
)


def is_persistence_level(level: str) -> bool:
    """Whether a thinking picker value is a persistence level selector."""
    return level in PERSISTENCE_LEVELS


# The effort each persistence level mandates when the user has not overridden it.
PERSISTENCE_LEVEL_DEFAULT_EFFORTS: dict[str, str] = {
    PERSISTENCE_LEVEL_PERSISTENT: "high",
    PERSISTENCE_LEVEL_FREEHAND: "medium",
}

# The config key holding each level's effort override ("" = the default).
PERSISTENCE_LEVEL_EFFORT_KEYS: dict[str, str] = {
    PERSISTENCE_LEVEL_PERSISTENT: "persistent_effort",
    PERSISTENCE_LEVEL_FREEHAND: "freehand_effort",
}

# The system prompt each level selects.
PERSISTENCE_LEVEL_PROMPTS: dict[str, str] = {
    PERSISTENCE_LEVEL_PERSISTENT: "cli_autonomous",
    PERSISTENCE_LEVEL_FREEHAND: "cli_freehand",
}


def append_persistence_levels(levels: list[str]) -> list[str]:
    """A picker's level list with the persistence levels appended, unsorted inputs
    aside: the projection calls this in one place instead of three.
    """
    return [*levels, *(v for v in PERSISTENCE_LEVELS if v not in levels)]


def persistence_effort_for(
    level: str,
    requested: str | None,
    stored: str,
    model_levels: list[str],
    model_thinking: str = "",
) -> str:
    """The effort a persistence level runs at: the picker's ←→ choice first, then
    the stored override, then the level's default — clamped to the model's
    own levels, so an unsupported effort can never 400 a later call.
    """
    effort = (
        requested if requested is not None else stored
    ) or PERSISTENCE_LEVEL_DEFAULT_EFFORTS[level]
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
