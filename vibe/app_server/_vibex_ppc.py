"""Vibex PPC loop — safety-hardened implementation per ADR 0025.

Security model:
- static_gate is the ONLY safety barrier. It uses exact path matching against
  real VibeConfigSchema keys, binds ops to their declared component via
  per-component path allowlists, and rejects root/empty JSON pointers.
- FROZEN_PATHS lists real config keys that no proposal may ever touch.
- Component allowlists define which paths each component may edit.
- GATED_COMPONENTS require explicit human approval at adopt time.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

# ─── Frozen paths: real VibeConfigSchema keys, never editable ─────────────
# Verified against vibe/core/config/vibe_schema.py field names.
FROZEN_PATHS: frozenset[str] = frozenset({
    "/bypass_tool_permissions",
    "/default_approval_policy",
    "/approval_timeout_seconds",
    "/vibe_bot_max_approval_policy",
    "/enable_auto_approve",
    "/experimental_enable_sandbox",
    "/sandbox",
    "/enable_telemetry",
    "/client_key",
    "/client_key_passphrase",
    "/enable_mcp",
    "/enable_connectors",
    "/mcp_servers",
    "/connectors",
    "/providers",
    "/models",
    "/active_model",
    "/allowed_models",
    "/tools",
    "/enabled_tools",
    "/disabled_tools",
    "/enabled_skills",
    "/enabled_plugins",
    "/default_agent",
    "/pr_auto_merge_new_prs",
    "/pr_auto_fix_new_prs",
    "/experimental_enable_pr_auto_fix",
    "/system_prompt_id",
    "/system_prompt_behavior",
    "/model_system_prompts",
    "/vibex_level",
})

# ─── Component → allowed path prefixes ────────────────────────────────────
# Deny by default: a proposal can only touch paths within its component's
# allowlist. This binds ops to the declared component.
COMPONENT_PATH_ALLOWLIST: dict[str, frozenset[str]] = {
    "system_prompt": frozenset({
        "/system_prompt_text",       # rendered prompt text (not the id)
        "/prompt_fragments",
    }),
    "tool_guidance": frozenset({
        "/tool_guidance_text",
        "/tool_descriptions",
    }),
    "skills": frozenset({
        "/skill_instructions",
        "/skill_guidance",
    }),
    "tools": frozenset({
        "/tool_config",
    }),
    "subagents": frozenset({
        "/subagent_config",
    }),
    "memory_policy": frozenset({
        "/memory_policy_text",
    }),
}

AUTO_COMPONENTS: frozenset[str] = frozenset({
    "system_prompt", "tool_guidance", "skills",
})
GATED_COMPONENTS: frozenset[str] = frozenset({
    "tools", "subagents", "memory_policy",
})
EDITABLE_COMPONENTS: frozenset[str] = AUTO_COMPONENTS | GATED_COMPONENTS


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


# ─── Static gate: the ONLY safety barrier ────────────────────────────────

@dataclass
class GateResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_path_within(path: str, prefix: str) -> bool:
    """Exact match or path-segment boundary match. No bare prefix matching."""
    return path == prefix or path.startswith(prefix + "/")


def static_gate(proposal: Proposal) -> GateResult:
    """Validate without spending tokens. Safety-critical, do not skip.

    Checks:
    1. Component is editable (in EDITABLE_COMPONENTS)
    2. Every op path is within the component's allowlist
    3. No op touches a frozen path (exact or segment-boundary match)
    4. No root or empty JSON pointers
    5. text_patch ops have both old_text and new_text
    6. set ops have a value
    """
    errors: list[str] = []
    warnings: list[str] = []

    if proposal.component not in EDITABLE_COMPONENTS:
        errors.append(f"Component '{proposal.component}' is not editable")
        return GateResult(passed=False, errors=errors)

    if proposal.component in GATED_COMPONENTS:
        warnings.append(
            f"'{proposal.component}' requires human approval at adopt time"
        )

    allowlist = COMPONENT_PATH_ALLOWLIST.get(proposal.component, frozenset())
    if not allowlist:
        errors.append(f"No path allowlist for component '{proposal.component}'")
        return GateResult(passed=False, errors=errors)

    if not proposal.ops:
        errors.append("Proposal has no ops")
        return GateResult(passed=False, errors=errors)

    for op in proposal.ops:
        # Reject root/empty pointers — they replace the entire document
        if not op.path or not op.path.startswith("/"):
            errors.append(f"Invalid path '{op.path}': must start with '/'")
            continue

        # Check frozen paths (exact or segment-boundary)
        for frozen in FROZEN_PATHS:
            if _is_path_within(op.path, frozen):
                errors.append(f"Path '{op.path}' touches frozen '{frozen}'")

        # Check component allowlist — ops must be within the component's scope
        if not any(_is_path_within(op.path, allowed) for allowed in allowlist):
            errors.append(
                f"Path '{op.path}' not in allowlist for "
                f"component '{proposal.component}'"
            )

        # Validate op-specific requirements
        if op.op == "text_patch":
            if op.old_text is None or op.new_text is None:
                errors.append("text_patch requires old_text and new_text")
        elif op.op == "set":
            if op.value is None:
                errors.append("set requires a value")

    return GateResult(passed=len(errors) == 0, errors=errors, warnings=warnings)


# ─── Snapshot: hash the resolved config + prompt ─────────────────────────

def snapshot_digest(config_dict: dict[str, Any], prompt_text: str) -> str:
    """Hash the resolved config + prompt for optimistic concurrency."""
    combined = json.dumps(config_dict, sort_keys=True, default=str) + "\x00" + prompt_text
    return hashlib.sha256(combined.encode()).hexdigest()[:16]


# ─── Probe result ────────────────────────────────────────────────────────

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


# ─── Apply text patches: report which ops applied ────────────────────────

def apply_text_patches(
    content: str, proposal: Proposal
) -> tuple[str, list[str]]:
    """Apply text_patch ops. Returns (patched_content, list_of_errors).

    Unlike the previous version, this reports which ops failed to match
    so callers can treat a non-match as a probe failure.
    """
    errors: list[str] = []
    for i, op in enumerate(proposal.ops):
        if op.op != "text_patch":
            continue
        if op.old_text is None or op.new_text is None:
            errors.append(f"op[{i}]: text_patch missing old_text or new_text")
            continue
        if op.old_text not in content:
            errors.append(f"op[{i}]: old_text not found in content")
            continue
        content = content.replace(op.old_text, op.new_text, 1)
    return content, errors
