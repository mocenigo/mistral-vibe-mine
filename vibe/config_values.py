from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

AUTO_THEME = "auto"
DEFAULT_THEME = AUTO_THEME
DEFAULT_LOG_LEVEL = "WARNING"

type AudioClient = Literal["mistral"]
THINKING_LEVELS: tuple[str, ...] = ("off", "low", "medium", "high", "xhigh", "max")

# Vibex mode levels — separate from reasoning effort levels.
# These appear in the thinking picker but are mode selectors, not effort levels.
# When selected, the server changes the system prompt and enables features
# rather than sending a reasoning effort to the model provider.
VIBEX_LEVEL_PERSISTENT = "persistent"
VIBEX_LEVEL_PPC = "persistent-ppc"
VIBEX_LEVEL_FREEHAND = "persistent-ppc-freehand"
VIBEX_LEVELS: tuple[str, ...] = (
    VIBEX_LEVEL_PERSISTENT,
    VIBEX_LEVEL_PPC,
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
