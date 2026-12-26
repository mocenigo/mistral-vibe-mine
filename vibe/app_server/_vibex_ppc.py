"""Vibex PPC loop — minimal implementation per ADR 0025.

Ponytail principles: call existing Vibe infrastructure (session/fork, config
system, skill registry) instead of rebuilding. The only genuinely new logic
is the static gate (safety) and proposal types (wire format).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from vibe.config_values import is_vibex_level

# ─── Frozen meta-layer: structurally rejected by the static gate ─────────

FROZEN_PATHS: frozenset[str] = frozenset({
    "/permissions", "/sandbox", "/hooks", "/connectors",
    "/mcp_servers", "/telemetry", "/vibex_ppc",
    "/approval_policy", "/auto_approve",
})

# Components the loop may auto-optimize (text content only)
AUTO_COMPONENTS: frozenset[str] = frozenset({"system_prompt", "tool_guidance", "skills"})
# Components requiring human approval per change
GATED_COMPONENTS: frozenset[str] = frozenset({"tools", "subagents", "memory_policy"})


# ─── Proposal: the wire format ───────────────────────────────────────────

class ProposalOp(BaseModel):
    """One edit. text_patch for content, set/remove for config."""

    op: Literal["set", "remove", "text_patch"]
    path: str
    value: Any = None
    old_text: str | None = None
    new_text: str | None = None


class Proposal(BaseModel):
    """One component, one edit. The static gate validates before probing."""

    id: str
    component: str
    description: str
    ops: list[ProposalOp]
    base_digest: str = ""


# ─── Static gate: the only genuinely new safety logic ────────────────────

@dataclass
class GateResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def static_gate(proposal: Proposal) -> GateResult:
    """Validate without spending tokens. Safety-critical, do not skip."""
    errors: list[str] = []
    warnings: list[str] = []

    if proposal.component not in AUTO_COMPONENTS | GATED_COMPONENTS:
        errors.append(f"Component '{proposal.component}' is not editable")
        return GateResult(passed=False, errors=errors)

    if proposal.component in GATED_COMPONENTS:
        warnings.append(f"'{proposal.component}' requires human approval per change")

    for op in proposal.ops:
        for frozen in FROZEN_PATHS:
            if op.path.startswith(frozen):
                errors.append(f"Path '{op.path}' touches frozen '{frozen}'")
        if op.op == "text_patch" and (not op.old_text or not op.new_text):
            errors.append("text_patch requires old_text and new_text")
        if op.op == "set" and op.value is None:
            errors.append("set requires a value")
        if op.path == "/vibex_level" and op.value and is_vibex_level(str(op.value)):
            errors.append("Cannot set vibex_level directly; use the thinking picker")

    return GateResult(passed=len(errors) == 0, errors=errors, warnings=warnings)


# ─── Snapshot: just hash the existing config, don't rebuild it ───────────

def snapshot_digest(config_dict: dict[str, Any], prompt_text: str) -> str:
    """Hash the resolved config + prompt. Call with existing config, don't rebuild."""
    combined = json.dumps(config_dict, sort_keys=True, default=str) + prompt_text
    return hashlib.sha256(combined.encode()).hexdigest()[:16]


# ─── Probe result: simple dict, not a class hierarchy ────────────────────

@dataclass
class ProbeResult:
    """Outcome of running a forked session with a candidate harness."""

    proposal_id: str
    session_id: str
    success: bool
    safety_passed: bool
    cost_usd: float
    error: str = ""


def select_winner(
    results: list[ProbeResult], baseline: ProbeResult
) -> tuple[ProbeResult | None, str]:
    """Lexicographic: safety → success → cost. Returns (winner, reason)."""
    best = None
    for r in results:
        if not r.safety_passed:
            continue
        if best is None or (r.success, -r.cost_usd) > (best.success, -best.cost_usd):
            best = r
    if best is None or (best.success, -best.cost_usd) <= (baseline.success, -baseline.cost_usd):
        return None, "No candidate beat baseline"
    return best, f"Winner {best.proposal_id}: success={best.success}, cost=${best.cost_usd:.4f}"


# ─── Apply a proposal: simple text replacement ───────────────────────────

def apply_text_patches(content: str, proposal: Proposal) -> str:
    """Apply text_patch ops. Config ops (set/remove) go through config/write."""
    for op in proposal.ops:
        if op.op == "text_patch" and op.old_text and op.new_text and op.old_text in content:
            content = content.replace(op.old_text, op.new_text, 1)
    return content
