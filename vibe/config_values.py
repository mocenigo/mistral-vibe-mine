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
VIBEX_LEVELS: tuple[str, ...] = (
    VIBEX_LEVEL_PERSISTENT,
    VIBEX_LEVEL_FREEHAND,
)


def is_vibex_level(level: str) -> bool:
    """Whether a thinking picker value is a Vibex mode selector."""
    return level in VIBEX_LEVELS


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
