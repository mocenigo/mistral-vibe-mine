"""The persistence-level effort resolver and level tables."""

from __future__ import annotations

import pytest

from vibe.config_values import (
    PERSISTENCE_LEVEL_DEFAULT_EFFORTS,
    PERSISTENCE_LEVEL_EFFORT_KEYS,
    PERSISTENCE_LEVEL_PROMPTS,
    PERSISTENCE_LEVELS,
    append_persistence_levels,
    is_persistence_level,
    persistence_effort_for,
)


def test_level_tables_stay_aligned() -> None:
    """Every level has a prompt, a default effort, and an override key."""
    assert set(PERSISTENCE_LEVELS) == set(PERSISTENCE_LEVEL_PROMPTS)
    assert set(PERSISTENCE_LEVELS) == set(PERSISTENCE_LEVEL_DEFAULT_EFFORTS)
    assert set(PERSISTENCE_LEVELS) == set(PERSISTENCE_LEVEL_EFFORT_KEYS)
    assert PERSISTENCE_LEVEL_DEFAULT_EFFORTS["persistent"] == "high"
    assert PERSISTENCE_LEVEL_DEFAULT_EFFORTS["persistent-freehand"] == "medium"


def test_is_persistence_level() -> None:
    assert is_persistence_level("persistent")
    assert is_persistence_level("persistent-freehand")
    assert not is_persistence_level("high")
    assert not is_persistence_level("")


def test_append_persistence_levels_appends_once() -> None:
    """The picker list gets the persistence levels after the model's own, without
    duplicates even when called twice.
    """
    once = append_persistence_levels(["low", "high"])
    twice = append_persistence_levels(once)
    assert once == ["low", "high", "persistent", "persistent-freehand"]
    assert twice == once


@pytest.mark.parametrize(
    ("requested", "stored", "expected"),
    [
        # Nothing chosen: stored override, then the level's default.
        (None, "", "high"),
        (None, "low", "low"),
        # A picker choice beats the stored override; "" is back to default.
        ("medium", "low", "medium"),
        ("", "low", "high"),
    ],
)
def test_persistence_effort_for_resolution_order(
    requested: str | None, stored: str, expected: str
) -> None:
    # A model that accepts every choice, so only the order shows.
    assert (
        persistence_effort_for(
            "persistent", requested, stored, ["low", "medium", "high", "max"], "high"
        )
        == expected
    )


def test_persistence_effort_for_clamps_to_model_levels() -> None:
    """A requested or stored effort the model rejects falls back to one it
    accepts: its configured thinking first, then high/max/low, then first.
    """
    # 'medium' unsupported on a low/high/max model with thinking='high'.
    assert (
        persistence_effort_for(
            "persistent-freehand", "medium", "", ["low", "high", "max"], "high"
        )
        == "high"
    )
    # Model configured for 'low': the clamp prefers what it runs at.
    assert (
        persistence_effort_for("persistent", "high", "", ["low", "max"], "low") == "low"
    )
    # No levels known: the choice passes through untouched.
    assert persistence_effort_for("persistent", "max", "", [], "") == "max"
    assert persistence_effort_for("persistent", None, "max", [], "") == "max"
