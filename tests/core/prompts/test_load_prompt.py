from __future__ import annotations

from pathlib import Path

import pytest

from vibe.core import prompts
from vibe.core.prompts import MissingPromptFileError, load_system_prompt


def test_builtin_prompt_missing_on_disk_reports_a_changed_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The app was replaced or removed on disk while the app server kept running.
    monkeypatch.setattr(prompts, "PROMPTS_DIR", tmp_path)

    with pytest.raises(ValueError) as error:
        load_system_prompt("cli")

    assert not isinstance(error.value, MissingPromptFileError)
    message = str(error.value)
    assert "Built-in system_prompt_id 'cli' is missing" in message
    assert "Restart Vibe, or reinstall it" in message
    assert "Must be one of the available prompts" not in message


def test_unknown_prompt_id_is_still_reported_as_invalid() -> None:
    with pytest.raises(MissingPromptFileError, match="Must be one of the available"):
        load_system_prompt("no_such_prompt")


@pytest.mark.parametrize("prompt_id", ["cli_autonomous", "cli_freehand"])
def test_persistence_prompts_require_durable_plan_recovery(prompt_id: str) -> None:
    prompt = " ".join(
        (prompts.PROMPTS_DIR / f"{prompt_id}.md")
        .read_text(encoding="utf-8")
        .lower()
        .split()
    )
    for phrase in (
        "save every plan explicitly",
        "unified_harness_scratchpad",
        "compaction",
        "summarization",
        "resume or restart",
        "rewind",
        "session move or fork",
        "agent or model switch",
        "context truncation",
        "do not restart the plan",
        "completed steps",
        "double-check",
        "superseded",
        "loop or repeated workflow",
        "useful later",
    ):
        assert phrase in prompt
