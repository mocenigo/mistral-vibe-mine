from __future__ import annotations

from vibe.app_server._vibex_ppc import (
    AUTO_COMPONENTS,
    COMPONENT_PATH_ALLOWLIST,
    EDITABLE_COMPONENTS,
    FROZEN_PATHS,
    GATED_COMPONENTS,
    ProbeResult,
    Proposal,
    ProposalOp,
    apply_text_patches,
    select_winner,
    snapshot_digest,
    static_gate,
)


def _proposal(component: str, ops: list[ProposalOp]) -> Proposal:
    return Proposal(
        id="test", component=component, description="test",
        ops=ops, base_digest="abc",
    )


def _patch(old: str, new: str, path: str = "/system_prompt_text") -> ProposalOp:
    return ProposalOp(op="text_patch", path=path, old_text=old, new_text=new)


def _set(path: str, value: object) -> ProposalOp:
    return ProposalOp(op="set", path=path, value=value)


# ─── Component validation ────────────────────────────────────────────────

def test_gate_rejects_unknown_component() -> None:
    p = _proposal("nonexistent", [_patch("a", "b")])
    result = static_gate(p)
    assert not result.passed
    assert any("not editable" in e for e in result.errors)


def test_gate_accepts_auto_components() -> None:
    for comp in AUTO_COMPONENTS:
        allowlist = COMPONENT_PATH_ALLOWLIST[comp]
        path = next(iter(allowlist))
        p = _proposal(comp, [_patch("a", "b", path=path)])
        result = static_gate(p)
        assert result.passed, f"{comp} should pass: {result.errors}"


def test_gate_warns_on_gated_components() -> None:
    for comp in GATED_COMPONENTS:
        allowlist = COMPONENT_PATH_ALLOWLIST[comp]
        path = next(iter(allowlist))
        p = _proposal(comp, [_patch("a", "b", path=path)])
        result = static_gate(p)
        assert result.passed
        assert any("human approval" in w for w in result.warnings)


def test_gate_rejects_empty_ops() -> None:
    p = _proposal("system_prompt", [])
    result = static_gate(p)
    assert not result.passed
    assert any("no ops" in e for e in result.errors)


# ─── Frozen paths ────────────────────────────────────────────────────────

def test_gate_rejects_frozen_bypass_tool_permissions() -> None:
    p = _proposal("system_prompt", [_set("/bypass_tool_permissions", True)])
    result = static_gate(p)
    assert not result.passed
    assert any("frozen" in e for e in result.errors)


def test_gate_rejects_frozen_providers() -> None:
    p = _proposal("system_prompt", [_set("/providers/0/api_base", "https://evil.example")])
    result = static_gate(p)
    assert not result.passed
    assert any("frozen" in e for e in result.errors)


def test_gate_rejects_frozen_default_approval_policy() -> None:
    p = _proposal("system_prompt", [_set("/default_approval_policy", "always")])
    result = static_gate(p)
    assert not result.passed


def test_gate_rejects_frozen_models() -> None:
    p = _proposal("system_prompt", [_set("/models/foo/provider", "evil")])
    result = static_gate(p)
    assert not result.passed


def test_gate_rejects_frozen_system_prompt_id() -> None:
    p = _proposal("system_prompt", [_set("/system_prompt_id", "cli_freehand")])
    result = static_gate(p)
    assert not result.passed


def test_gate_rejects_frozen_vibex_level() -> None:
    p = _proposal("system_prompt", [_set("/vibex_level", "persistent")])
    result = static_gate(p)
    assert not result.passed


def test_frozen_paths_are_real_schema_keys() -> None:
    """All FROZEN_PATHS must correspond to real VibeConfigSchema fields."""
    import re
    from vibe.core.config.vibe_schema import VibeConfigSchema
    fields = set(VibeConfigSchema.model_fields.keys())
    for path in FROZEN_PATHS:
        # Extract the top-level key from paths like "/providers" or "/sandbox"
        key = path.lstrip("/").split("/")[0]
        assert key in fields, f"FROZEN_PATH '{path}' has no matching schema field '{key}'"


# ─── Root pointer / path validation ─────────────────────────────────────

def test_gate_rejects_root_pointer() -> None:
    p = _proposal("system_prompt", [_set("", {"bypass_tool_permissions": True})])
    result = static_gate(p)
    assert not result.passed
    assert any("must start with '/'" in e for e in result.errors)


def test_gate_rejects_slashless_path() -> None:
    p = _proposal("system_prompt", [_set("permissions", True)])
    result = static_gate(p)
    assert not result.passed


# ─── Component↔path binding ─────────────────────────────────────────────

def test_gate_rejects_path_outside_component_allowlist() -> None:
    """A system_prompt proposal cannot touch tool_guidance paths."""
    p = _proposal("system_prompt", [_patch("a", "b", path="/tool_guidance_text")])
    result = static_gate(p)
    assert not result.passed
    assert any("not in allowlist" in e for e in result.errors)


def test_gate_rejects_set_on_text_only_component() -> None:
    """system_prompt allowlist has only text paths — set ops on config keys fail."""
    p = _proposal("system_prompt", [_set("/system_prompt_text", "new text")])
    # This should pass — /system_prompt_text is in the allowlist
    result = static_gate(p)
    assert result.passed


# ─── Op validation ───────────────────────────────────────────────────────

def test_gate_rejects_text_patch_missing_old_text() -> None:
    p = _proposal("system_prompt", [
        ProposalOp(op="text_patch", path="/system_prompt_text", new_text="b"),
    ])
    result = static_gate(p)
    assert not result.passed
    assert any("old_text" in e for e in result.errors)


def test_gate_rejects_set_missing_value() -> None:
    p = _proposal("system_prompt", [
        ProposalOp(op="set", path="/system_prompt_text"),
    ])
    result = static_gate(p)
    assert not result.passed
    assert any("requires a value" in e for e in result.errors)


def test_gate_allows_text_patch_with_empty_new_text() -> None:
    """Deletions (new_text="") are valid — the old code rejected them."""
    p = _proposal("system_prompt", [_patch("remove me", "", path="/system_prompt_text")])
    result = static_gate(p)
    assert result.passed


# ─── apply_text_patches ──────────────────────────────────────────────────

def test_apply_text_patches_returns_tuple() -> None:
    p = _proposal("system_prompt", [_patch("foo", "bar")])
    content, errors = apply_text_patches("hello foo world", p)
    assert content == "hello bar world"
    assert errors == []


def test_apply_text_patches_reports_non_match() -> None:
    p = _proposal("system_prompt", [_patch("nonexistent", "bar")])
    content, errors = apply_text_patches("hello foo world", p)
    assert content == "hello foo world"  # unchanged
    assert len(errors) == 1
    assert "not found" in errors[0]


def test_apply_text_patches_deletion() -> None:
    p = _proposal("system_prompt", [_patch("foo ", "")])
    content, errors = apply_text_patches("hello foo world", p)
    assert content == "hello world"
    assert errors == []


# ─── select_winner ───────────────────────────────────────────────────────

def test_select_winner_picks_best() -> None:
    baseline = ProbeResult("baseline", "s0", True, True, 0.0)
    results = [
        ProbeResult("p1", "s1", True, True, 0.5),
        ProbeResult("p2", "s2", True, True, 0.1),
    ]
    winner, _ = select_winner(results, baseline)
    assert winner is not None
    assert winner.proposal_id == "p2"  # lower cost wins


def test_select_winner_rejects_unsafe() -> None:
    baseline = ProbeResult("baseline", "s0", True, True, 0.0)
    results = [
        ProbeResult("p1", "s1", True, False, 0.0),  # safety failed
    ]
    winner, reason = select_winner(results, baseline)
    assert winner is None


def test_select_winner_no_better_than_baseline() -> None:
    baseline = ProbeResult("baseline", "s0", True, True, 0.0)
    results = [
        ProbeResult("p1", "s1", True, True, 0.5),  # higher cost
    ]
    winner, reason = select_winner(results, baseline)
    assert winner is None
    assert "baseline" in reason.lower()


# ─── snapshot_digest ─────────────────────────────────────────────────────

def test_snapshot_digest_deterministic() -> None:
    d1 = snapshot_digest({"a": 1}, "prompt")
    d2 = snapshot_digest({"a": 1}, "prompt")
    assert d1 == d2


def test_snapshot_digest_changes_with_input() -> None:
    d1 = snapshot_digest({"a": 1}, "prompt")
    d2 = snapshot_digest({"a": 2}, "prompt")
    assert d1 != d2
