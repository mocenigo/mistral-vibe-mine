from __future__ import annotations

from pathlib import Path

import pytest

from vibe.core import prompts
from vibe.core.prompts import MissingPromptFileError, load_system_prompt

PERSISTENT_PROMPT_IDS = ("cli_autonomous", "cli_freehand")
LIVENESS_BEGIN = "<!-- BEGIN SUBAGENT LIVENESS -->"
LIVENESS_END = "<!-- END SUBAGENT LIVENESS -->"


def _read_prompt(prompt_id: str) -> str:
    return (prompts.PROMPTS_DIR / f"{prompt_id}.md").read_text(encoding="utf-8")


def _liveness_section(prompt_id: str) -> str:
    prompt = _read_prompt(prompt_id)
    assert prompt.count(LIVENESS_BEGIN) == 1
    assert prompt.count(LIVENESS_END) == 1
    section = prompt.split(LIVENESS_BEGIN, 1)[1].split(LIVENESS_END, 1)[0]
    return f"{LIVENESS_BEGIN}{section}{LIVENESS_END}"


def _assert_liveness_phrases(prompt_id: str, phrases: tuple[str, ...]) -> None:
    prompt = " ".join(_liveness_section(prompt_id).lower().split())
    for phrase in phrases:
        assert phrase in prompt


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


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_persistence_prompts_require_durable_plan_recovery(prompt_id: str) -> None:
    prompt = " ".join(_read_prompt(prompt_id).lower().split())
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


def test_subagent_liveness_section_is_byte_identical() -> None:
    sections = [_liveness_section(prompt_id) for prompt_id in PERSISTENT_PROMPT_IDS]
    assert sections[0] == sections[1]


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_subagent_liveness_covers_states_and_acceptance(prompt_id: str) -> None:
    _assert_liveness_phrases(
        prompt_id,
        (
            "best-effort coordination",
            "not a hard watchdog",
            "guarantee of unattended recovery",
            "working/starting",
            "complete with accepted output",
            "output pending",
            "idle incomplete",
            "failed",
            "interrupted",
            "deleting",
            "tombstone",
            "missing",
            "unknown",
            "orphaned",
            "status-read failure",
            "never duplicate completed work or mass-restart children as a group",
            "mechanical acceptance check passes",
            "completion is visible but the result has not been received or accepted",
        ),
    )


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_subagent_liveness_preserves_registry_and_child_progress(
    prompt_id: str,
) -> None:
    _assert_liveness_phrases(
        prompt_id,
        (
            "per-child registry",
            "plan.md",
            "todo list holds coarse phases only",
            "not an h2/ppc snapshot",
            "before every read-modify-write update and after context loss",
            "never reconstruct registry state from memory",
            "stable id",
            "root session",
            "child path/attempt link",
            "deliverable",
            "mechanical acceptance check",
            "result state",
            "outcome generation",
            "inherited recovery budget",
            "progress.md",
            "child's own scratchpad",
            "touched paths",
            "done and pending work",
            "deliverable location",
            "restate delivered results and never redo them",
            "otherwise continue from",
            "return the required deliverable",
        ),
    )


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_subagent_liveness_bounds_recovery_without_duplicate_work(
    prompt_id: str,
) -> None:
    _assert_liveness_phrases(
        prompt_id,
        (
            "record and await running, reserved, and pending children",
            "do not send them status, continuation, or revision messages",
            "idle with no visible result",
            "one bounded wait",
            "outcome unknown",
            "one status/restate request",
            "never respawn solely because a child is idle",
            "`idle incomplete` requires positive evidence",
            "interrupt only for positive evidence or an exhausted assignment wait budget",
            "observe a terminal state and read the outcome before considering replacement",
            "at most three child-directed actions per assignment",
            "including status requests, inherited by replacements",
            "at most one action per",
            "assignment id, child path, outcome generation or unknown",
            "status-read retries do not consume the child-action budget",
            "before replacement, observe the terminal state and outcome",
            "run the acceptance check against the actual workspace",
            "give the new named child the observed partial state and touched paths",
            "mark the old attempt superseded in the same registry update",
            "retry only tool timeouts and transient network failures",
            "sandbox/policy refusals",
            "default to non-retryable",
        ),
    )


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_subagent_liveness_handles_adoption_and_resume_conservatively(
    prompt_id: str,
) -> None:
    _assert_liveness_phrases(
        prompt_id,
        (
            "adopt unregistered running children",
            "never interrupt solely for being unregistered",
            "reconstruct their acceptance check or mark it explicitly unknown",
            "receive and escalate unknown-check results; never accept them",
            "same-session resume revalidates saved children; do not orphan them",
            "rows from a different root session are orphaned and not retried",
            "grandchildren are out of scope",
        ),
    )


@pytest.mark.parametrize("prompt_id", PERSISTENT_PROMPT_IDS)
def test_subagent_liveness_bounds_checks_and_turn_end(prompt_id: str) -> None:
    _assert_liveness_phrases(
        prompt_id,
        (
            "notifications, wait timeouts, phase boundaries, before recovery, and before turn end",
            "no tight polling",
            "bounded reconciliation is the persistent-mode exception to default no-poll guidance",
            "before ending a turn with unresolved assignments",
            "bounded 60-second wait slices",
            "default ten",
            "assignment's recorded wait-slice count",
            "at the cap, leave children running",
            "record parked state",
            "report last state, error, budget, and next action",
            "never park silently or loop forever",
        ),
    )
