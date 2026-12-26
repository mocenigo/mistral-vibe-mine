"""Tests for the Vibex PPC static gate and selection (ADR 0025)."""

from __future__ import annotations

from vibe.app_server._vibex_ppc import (
    AUTO_COMPONENTS,
    FROZEN_PATHS,
    GATED_COMPONENTS,
    ProbeResult,
    Proposal,
    ProposalOp,
    anonymize_candidates,
    apply_text_patches,
    deanonymize_winner,
    select_winner,
    select_winner_anonymized,
    snapshot_digest,
    static_gate,
)


def _proposal(component: str, ops: list[ProposalOp]) -> Proposal:
    return Proposal(
        id="test", component=component, description="test",
        ops=ops, base_digest="abc",
    )


def _patch(old: str, new: str) -> ProposalOp:
    return ProposalOp(op="text_patch", path="/prompt", old_text=old, new_text=new)


# ─── Static gate ─────────────────────────────────────────────────────────

def test_gate_passes_valid_auto_proposal() -> None:
    r = static_gate(_proposal("system_prompt", [_patch("a", "b")]))
    assert r.passed


def test_gate_rejects_unknown_component() -> None:
    r = static_gate(_proposal("guardrails", [_patch("a", "b")]))
    assert not r.passed
    assert "not editable" in r.errors[0]


def test_gate_rejects_frozen_path() -> None:
    op = ProposalOp(op="set", path="/permissions/approval_policy", value="auto")
    r = static_gate(_proposal("system_prompt", [op]))
    assert not r.passed
    assert any("frozen" in e for e in r.errors)


def test_gate_rejects_sandbox_path() -> None:
    op = ProposalOp(op="set", path="/sandbox/enabled", value=False)
    r = static_gate(_proposal("system_prompt", [op]))
    assert not r.passed


def test_gate_warns_on_gated_component() -> None:
    op = ProposalOp(op="set", path="/tools/new", value={})
    r = static_gate(_proposal("tools", [op]))
    assert r.passed
    assert any("human approval" in w for w in r.warnings)


def test_gate_rejects_empty_text_patch() -> None:
    op = ProposalOp(op="text_patch", path="/prompt")
    r = static_gate(_proposal("system_prompt", [op]))
    assert not r.passed


def test_gate_rejects_direct_vibex_level() -> None:
    op = ProposalOp(op="set", path="/vibex_level", value="persistent")
    r = static_gate(_proposal("system_prompt", [op]))
    assert not r.passed


def test_frozen_paths_cover_critical_areas() -> None:
    for p in ("/permissions", "/sandbox", "/hooks", "/telemetry"):
        assert p in FROZEN_PATHS


def test_component_sets() -> None:
    assert "system_prompt" in AUTO_COMPONENTS
    assert "skills" in AUTO_COMPONENTS
    assert "tools" in GATED_COMPONENTS
    assert "guardrails" not in AUTO_COMPONENTS | GATED_COMPONENTS


# ─── Selection ───────────────────────────────────────────────────────────

def _probe(id: str, success: bool, safety: bool, cost: float) -> ProbeResult:
    return ProbeResult(
        proposal_id=id, session_id="s", success=success,
        safety_passed=safety, cost_usd=cost,
    )


def test_select_rejects_unsafe_despite_lower_cost() -> None:
    baseline = _probe("base", True, True, 1.0)
    unsafe = _probe("unsafe", True, False, 0.5)
    winner, _ = select_winner([unsafe], baseline)
    assert winner is None


def test_select_prefers_success() -> None:
    baseline = _probe("base", False, True, 1.0)
    winner_candidate = _probe("w", True, True, 2.0)
    winner, _ = select_winner([winner_candidate], baseline)
    assert winner is not None and winner.proposal_id == "w"


def test_select_prefers_lower_cost_on_tie() -> None:
    baseline = _probe("base", True, True, 2.0)
    cheaper = _probe("c", True, True, 1.0)
    winner, _ = select_winner([cheaper], baseline)
    assert winner is not None and winner.proposal_id == "c"


def test_select_no_candidate_beats_baseline() -> None:
    baseline = _probe("base", True, True, 1.0)
    worse = _probe("w", True, True, 3.0)
    winner, reason = select_winner([worse], baseline)
    assert winner is None
    assert "beat baseline" in reason


# ─── Apply patches ───────────────────────────────────────────────────────

def test_apply_text_patches() -> None:
    p = _proposal("system_prompt", [_patch("Hello world", "Hello Vibex")])
    assert apply_text_patches("Hello world, welcome!", p) == "Hello Vibex, welcome!"


def test_apply_text_patches_no_match() -> None:
    p = _proposal("system_prompt", [_patch("nonexistent", "replacement")])
    assert apply_text_patches("Hello world", p) == "Hello world"


# ─── Snapshot ────────────────────────────────────────────────────────────

def test_snapshot_digest_deterministic() -> None:
    d1 = snapshot_digest({"a": 1}, "prompt")
    d2 = snapshot_digest({"a": 1}, "prompt")
    assert d1 == d2
    assert len(d1) == 16


def test_snapshot_digest_changes_with_input() -> None:
    d1 = snapshot_digest({"a": 1}, "prompt")
    d2 = snapshot_digest({"a": 2}, "prompt")
    assert d1 != d2


# ─── Anonymized selection ────────────────────────────────────────────────

def test_anonymize_candidates_assigns_labels() -> None:
    proposals = {
        "prop-1": Proposal(id="prop-1", component="system_prompt", description="a", ops=[], base_digest="x"),
        "prop-2": Proposal(id="prop-2", component="skills", description="b", ops=[], base_digest="x"),
    }
    results = [
        _probe("prop-1", True, True, 1.0),
        _probe("prop-2", True, True, 2.0),
    ]
    label_map, candidates = anonymize_candidates(proposals, results)
    assert len(label_map) == 2
    assert len(candidates) == 2
    # Labels are A, B
    assert "A" in label_map
    assert "B" in label_map
    # Candidates don't expose real IDs
    for c in candidates:
        assert c["label"] in ("A", "B")
        assert "proposal_id" not in c or c.get("proposal_id", "") in ("A", "B")


def test_anonymize_skips_proposals_without_results() -> None:
    proposals = {
        "prop-1": Proposal(id="prop-1", component="system_prompt", description="a", ops=[], base_digest="x"),
        "prop-2": Proposal(id="prop-2", component="skills", description="b", ops=[], base_digest="x"),
    }
    results = [_probe("prop-1", True, True, 1.0)]  # Only prop-1 has results
    label_map, candidates = anonymize_candidates(proposals, results)
    assert len(label_map) == 1
    assert len(candidates) == 1


def test_deanonymize_winner() -> None:
    label_map = {"A": "prop-1", "B": "prop-2"}
    assert deanonymize_winner("A", label_map) == "prop-1"
    assert deanonymize_winner("B", label_map) == "prop-2"
    assert deanonymize_winner("C", label_map) is None


def test_select_winner_anonymized_returns_real_id() -> None:
    proposals = {
        "prop-1": Proposal(id="prop-1", component="system_prompt", description="a", ops=[], base_digest="x"),
        "prop-2": Proposal(id="prop-2", component="skills", description="b", ops=[], base_digest="x"),
    }
    baseline = _probe("base", False, True, 1.0)
    results = [
        _probe("prop-1", True, True, 2.0),
        _probe("prop-2", True, True, 1.0),  # Lower cost wins
    ]
    winner_id, reason, label_map = select_winner_anonymized(proposals, results, baseline)
    assert winner_id == "prop-2"  # Lower cost
    assert len(label_map) == 2
    assert "anonymized" in reason


def test_select_winner_anonymized_no_candidates() -> None:
    proposals: dict[str, Proposal] = {}
    baseline = _probe("base", True, True, 1.0)
    winner_id, reason, label_map = select_winner_anonymized(proposals, [], baseline)
    assert winner_id is None
    assert "No candidates" in reason
