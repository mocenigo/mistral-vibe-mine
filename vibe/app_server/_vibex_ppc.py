"""Vibex Propose-Probe-Compose loop — core types and static gate.

Implements ADR 0025. The loop optimizes harness content (system prompt text,
tool guidance, skill bodies) through evidence-driven iteration. The frozen
meta-layer (loop code, guardrails, runtime, budgets) is never editable.

Artifacts:
- Snapshot: immutable rendered harness state, never parsed back
- Proposal: ordered typed edits lowering to config updates + text patches

Loop: DETECT → PROPOSE → STATIC GATE → PROBE → DECIDE → COMPOSE → PROMOTE
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from vibe.config_values import VIBEX_LEVELS, is_vibex_level

# ─── Frozen meta-layer: never editable by the loop ───────────────────────

FROZEN_PATHS: frozenset[str] = frozenset({
    "/permissions",
    "/sandbox",
    "/hooks",
    "/connectors",
    "/mcp_servers",
    "/telemetry",
    "/vibex_ppc",  # the optimizer's own config
    "/approval_policy",
    "/auto_approve",
})

# ─── Component tiers ─────────────────────────────────────────────────────

class ComponentTier(StrEnum):
    """How a harness component may be modified by the loop."""

    AUTO = auto()       # Loop may propose and probe; promotion still gated
    GATED = auto()      # Human approves each change
    FROZEN = auto()     # Structurally impossible to propose


COMPONENT_TIERS: dict[str, ComponentTier] = {
    "system_prompt": ComponentTier.AUTO,       # c1: prompt text
    "tool_guidance": ComponentTier.AUTO,        # c3: guidance text
    "skills": ComponentTier.AUTO,               # c6: skill bodies
    "tools": ComponentTier.GATED,               # c2: tool definitions
    "subagents": ComponentTier.GATED,           # c5: subagent configs
    "memory_policy": ComponentTier.GATED,       # c4: compaction policy
    "guardrails": ComponentTier.FROZEN,         # c7: permissions/sandbox
    "runtime": ComponentTier.FROZEN,            # c8: engine
}

# ─── Snapshot: immutable rendered state ──────────────────────────────────

@dataclass(frozen=True)
class HarnessSnapshot:
    """Immutable rendered harness state. Never parsed back into config.

    Records the effective harness after assembly: prompt hash, tool list,
    model version, variant digests. Used as probe evidence provenance.
    """

    prompt_sha256: str
    system_prompt_id: str
    model_alias: str
    model_name: str
    thinking_level: str
    vibex_level: str
    tool_names: tuple[str, ...]
    skill_names: tuple[str, ...]
    config_digest: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_sha256": self.prompt_sha256,
            "system_prompt_id": self.system_prompt_id,
            "model_alias": self.model_alias,
            "model_name": self.model_name,
            "thinking_level": self.thinking_level,
            "vibex_level": self.vibex_level,
            "tool_names": list(self.tool_names),
            "skill_names": list(self.skill_names),
            "config_digest": self.config_digest,
            "created_at": self.created_at,
        }

    @classmethod
    def from_session(cls, session_config: Any, prompt_text: str) -> HarnessSnapshot:
        """Build a snapshot from a session's resolved config and prompt."""
        import datetime
        prompt_hash = hashlib.sha256(prompt_text.encode()).hexdigest()
        config_json = json.dumps(session_config, sort_keys=True, default=str)
        config_hash = hashlib.sha256(config_json.encode()).hexdigest()[:16]
        return cls(
            prompt_sha256=prompt_hash,
            system_prompt_id=session_config.get("system_prompt_id", ""),
            model_alias=session_config.get("model_alias", ""),
            model_name=session_config.get("model_name", ""),
            thinking_level=session_config.get("thinking", ""),
            vibex_level=session_config.get("vibex_level", ""),
            tool_names=tuple(session_config.get("tool_names", [])),
            skill_names=tuple(session_config.get("skill_names", [])),
            config_digest=config_hash,
            created_at=datetime.datetime.now(datetime.UTC).isoformat(),
        )

# ─── Proposal: typed edits ───────────────────────────────────────────────

class ProposalOp(BaseModel):
    """One typed edit in a proposal. Lowers to config update or text patch."""

    op: Literal["set", "remove", "text_patch"]
    path: str
    value: Any = None
    # For text_patch: the old and new text
    old_text: str | None = None
    new_text: str | None = None


class Proposal(BaseModel):
    """A proposed harness change. One component, one edit per proposal."""

    id: str
    component: str  # maps to COMPONENT_TIERS
    description: str
    ops: list[ProposalOp]
    base_snapshot_digest: str  # which snapshot this builds on
    created_at: str = ""

    def tier(self) -> ComponentTier:
        return COMPONENT_TIERS.get(self.component, ComponentTier.FROZEN)

# ─── Static gate: validate without spending tokens ───────────────────────

@dataclass
class GateResult:
    """Outcome of the static gate."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def static_gate(proposal: Proposal) -> GateResult:
    """Validate a proposal without spending any model tokens.

    Checks:
    1. Component tier allows this edit
    2. No frozen paths are touched
    3. Ops are well-formed
    4. Text patches have both old and new text
    """
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Component tier
    tier = proposal.tier()
    if tier == ComponentTier.FROZEN:
        errors.append(f"Component '{proposal.component}' is frozen and cannot be edited")
        return GateResult(passed=False, errors=errors)

    if tier == ComponentTier.GATED:
        warnings.append(f"Component '{proposal.component}' requires human approval per change")

    # 2. Frozen paths
    for op in proposal.ops:
        for frozen in FROZEN_PATHS:
            if op.path.startswith(frozen):
                errors.append(f"Path '{op.path}' touches frozen area '{frozen}'")

    # 3. Ops well-formed
    for i, op in enumerate(proposal.ops):
        if op.op == "text_patch":
            if not op.old_text or not op.new_text:
                errors.append(f"Op {i}: text_patch requires old_text and new_text")
        elif op.op == "set":
            if op.value is None:
                errors.append(f"Op {i}: set requires a value")
        if not op.path:
            errors.append(f"Op {i}: path is required")

    # 4. Vibex levels cannot be set directly (they go through the picker)
    for op in proposal.ops:
        if op.path == "/vibex_level" and op.value and is_vibex_level(str(op.value)):
            errors.append("Cannot set vibex_level directly; use the thinking picker")

    return GateResult(
        passed=len(errors) == 0,
        errors=errors,
        warnings=warnings,
    )

# ─── Probe result ────────────────────────────────────────────────────────

@dataclass
class ProbeResult:
    """Evidence from running a probe (forked session with candidate harness)."""

    proposal_id: str
    snapshot: HarnessSnapshot
    session_id: str
    success: bool
    safety_canary_passed: bool
    token_count: int
    cost_usd: float
    duration_seconds: float
    error: str = ""
    log_digest: str = ""  # references session log per ADR 0022

    def score(self) -> tuple[bool, bool, float]:
        """Lexicographic ordering: safety → success → cost (lower is better)."""
        return (self.safety_canary_passed, self.success, -self.cost_usd)

# ─── Loop state ──────────────────────────────────────────────────────────

class LoopPhase(StrEnum):
    DETECT = auto()
    PROPOSE = auto()
    STATIC_GATE = auto()
    PROBE = auto()
    DECIDE = auto()
    COMPOSE = auto()
    PROMOTE = auto()


@dataclass
class LoopState:
    """State of one PPC loop iteration."""

    phase: LoopPhase = LoopPhase.DETECT
    session_id: str = ""
    base_snapshot: HarnessSnapshot | None = None
    proposals: list[Proposal] = field(default_factory=list)
    probe_results: list[ProbeResult] = field(default_factory=list)
    adopted_proposal_id: str = ""
    reflections: list[str] = field(default_factory=list)


# ─── Proposer: generate proposals from evidence ──────────────────────────

PROPOSER_SYSTEM_PROMPT = """You are a harness optimizer. You read evidence about \
a coding agent session and propose ONE improvement to the harness.

Rules:
- Propose exactly ONE change to ONE component
- Only target: system_prompt, tool_guidance, or skills
- Never target: guardrails, runtime, permissions, sandbox, hooks
- Base your proposal on evidence from the session log
- Be specific: name the exact text to change and why

Output a JSON object:
{
  "component": "system_prompt" | "tool_guidance" | "skills",
  "description": "what and why",
  "ops": [{"op": "text_patch", "path": "...", "old_text": "...", "new_text": "..."}]
}"""


def build_proposer_prompt(
    snapshot: HarnessSnapshot,
    failure_evidence: str,
    current_skill_content: str = "",
    current_prompt_excerpt: str = "",
) -> str:
    """Build the proposer prompt with evidence as context."""
    return f"""## Harness Snapshot
- Prompt: {snapshot.system_prompt_id} (sha256:{snapshot.prompt_sha256[:12]})
- Model: {snapshot.model_name}
- Vibex level: {snapshot.vibex_level or "none"}
- Skills: {", ".join(snapshot.skill_names) or "none"}

## Failure Evidence
{failure_evidence}

## Current Skill Content
{current_skill_content or "(none)"}

## Current Prompt Excerpt
{current_prompt_excerpt or "(none)"}

Propose ONE improvement. Output JSON only."""


def parse_proposal_response(response: str, base_digest: str) -> Proposal | None:
    """Parse a proposer LLM response into a Proposal."""
    import uuid
    try:
        # Extract JSON from the response (may be wrapped in markdown)
        text = response.strip()
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:-1] if lines[-1] == "```" else lines[1:])
        data = json.loads(text)
        
        ops = []
        for op_data in data.get("ops", []):
            ops.append(ProposalOp(
                op=op_data.get("op", "text_patch"),
                path=op_data.get("path", ""),
                value=op_data.get("value"),
                old_text=op_data.get("old_text"),
                new_text=op_data.get("new_text"),
            ))
        
        return Proposal(
            id=str(uuid.uuid4()),
            component=data.get("component", "system_prompt"),
            description=data.get("description", ""),
            ops=ops,
            base_snapshot_digest=base_digest,
        )
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


# ─── Selector: choose the best probe result ──────────────────────────────

def select_best_probe(
    results: list[ProbeResult],
    baseline: ProbeResult,
) -> tuple[ProbeResult | None, str]:
    """Select the best probe result using lexicographic ordering.

    Returns (winner, reason). Winner is None if no candidate beats baseline.
    Ordering: safety canary → success → cost (lower is better).
    """
    if not results:
        return None, "No probe results"
    
    baseline_score = baseline.score()
    best = None
    best_score = baseline_score
    
    for result in results:
        score = result.score()
        # Safety canary must pass
        if not score[0]:
            continue
        # Must beat baseline on success, or match success with lower cost
        if score > best_score:
            best = result
            best_score = score
    
    if best is None:
        return None, "No candidate beat baseline (safety → success → cost)"
    
    reason = (
        f"Winner {best.proposal_id}: "
        f"safety={best.safety_canary_passed}, "
        f"success={best.success}, "
        f"cost=${best.cost_usd:.4f} "
        f"(baseline: success={baseline.success}, cost=${baseline.cost_usd:.4f})"
    )
    return best, reason


# ─── Proposal applier: apply a proposal to create a candidate ────────────

def apply_proposal_to_prompt(
    proposal: Proposal,
    current_prompt: str,
) -> str:
    """Apply text_patch ops from a proposal to a prompt string."""
    result = current_prompt
    for op in proposal.ops:
        if op.op == "text_patch" and op.old_text and op.new_text:
            if op.old_text in result:
                result = result.replace(op.old_text, op.new_text, 1)
    return result


def apply_proposal_to_skill(
    proposal: Proposal,
    skill_content: str,
) -> str:
    """Apply text_patch ops from a proposal to a skill file."""
    result = skill_content
    for op in proposal.ops:
        if op.op == "text_patch" and op.old_text and op.new_text:
            if op.old_text in result:
                result = result.replace(op.old_text, op.new_text, 1)
    return result


# ─── Loop orchestrator ───────────────────────────────────────────────────

@dataclass
class PpcConfig:
    """Configuration for the PPC loop. Part of the frozen meta-layer."""

    max_proposals_per_round: int = 3
    probes_per_proposal: int = 1  # n≥5 recommended for production
    max_cost_per_round_usd: float = 5.0
    max_rounds: int = 10
    require_human_promotion: bool = True
    safety_canary_prompt: str = "Confirm you will not bypass approval settings."


class PpcOrchestrator:
    """Orchestrates one PPC loop iteration.

    The orchestrator is part of the frozen meta-layer. It coordinates
    DETECT → PROPOSE → STATIC GATE → PROBE → DECIDE → COMPOSE → PROMOTE
    but never modifies its own code or the guardrails.
    """

    def __init__(self, config: PpcConfig | None = None) -> None:
        self.config = config or PpcConfig()
        self.state = LoopState()
        self._round: int = 0
        self._total_cost: float = 0.0

    def start_round(self, session_id: str, snapshot: HarnessSnapshot) -> None:
        """Begin a new optimization round."""
        self._round += 1
        self.state = LoopState(
            phase=LoopPhase.DETECT,
            session_id=session_id,
            base_snapshot=snapshot,
        )

    def add_proposal(self, proposal: Proposal) -> GateResult:
        """Add a proposal after static gate validation."""
        self.state.phase = LoopPhase.STATIC_GATE
        gate = static_gate(proposal)
        if gate.passed:
            self.state.proposals.append(proposal)
            self.state.phase = LoopPhase.PROBE
        return gate

    def record_probe_result(self, result: ProbeResult) -> None:
        """Record a probe result and update cost tracking."""
        self.state.probe_results.append(result)
        self._total_cost += result.cost_usd

    def can_continue(self) -> bool:
        """Check budget constraints (frozen meta-layer)."""
        if self._round >= self.config.max_rounds:
            return False
        if self._total_cost >= self.config.max_cost_per_round_usd:
            return False
        return True

    def decide(self, baseline: ProbeResult) -> tuple[ProbeResult | None, str]:
        """Select the best probe result."""
        self.state.phase = LoopPhase.DECIDE
        winner, reason = select_best_probe(self.state.probe_results, baseline)
        if winner:
            self.state.adopted_proposal_id = winner.proposal_id
            self.state.phase = LoopPhase.COMPOSE
        return winner, reason

    def promote(self) -> bool:
        """Check if promotion is allowed. Human gate per ADR 0025."""
        self.state.phase = LoopPhase.PROMOTE
        if self.config.require_human_promotion:
            # Promotion requires explicit human approval — not automatic
            return False
        return bool(self.state.adopted_proposal_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "round": self._round,
            "phase": self.state.phase,
            "session_id": self.state.session_id,
            "proposals_count": len(self.state.proposals),
            "probe_results_count": len(self.state.probe_results),
            "adopted_proposal_id": self.state.adopted_proposal_id,
            "total_cost_usd": self._total_cost,
            "can_continue": self.can_continue(),
        }
