# 0025 Vibex Recursive Harness Optimization

## Decision

Behind the `persistent-ppc` and `persistent-ppc-freehand` thinking levels, Vibex
runs a Propose-Probe-Compose (PPC) loop that optimizes harness content — system
prompt text, tool guidance, and skill bodies — through evidence-driven iteration.

- **Frozen meta-layer.** The loop's own code, the evaluator, guardrails
  (permissions, sandbox, approvals), the runtime engine, budgets, and the
  optimizer's own files are never editable by the loop. The validator rejects
  any proposal touching these.
- **Tiered components.** Auto-optimizable: system prompt text (c1), tool
  guidance (c3), skill bodies (c6). Human-gated per change: tool definitions
  (c2), subagent configs (c5), memory policy (c4). Structurally frozen:
  guardrails (c7), runtime (c8).
- **Two artifacts.** A snapshot (rendered prompt, resolved config, digests —
  immutable, never parsed back) and a proposal (ordered typed edits that lower
  to existing config update mechanisms plus text patches for skill/instruction
  bodies). No parallel file tree of the harness.
- **Loop phases.** DETECT (a real failure from session logs) → PROPOSE (one
  component, one edit) → STATIC GATE (parse, validate, compile, budget check —
  milliseconds, no tokens) → PROBE (fork the session, run with candidate,
  n≥5 per variant, fixed seeds) → DECIDE (safety canary must pass, then success,
  then cost — lexicographic) → COMPOSE (greedy, one component at a time,
  re-probed after each step) → PROMOTE (human approves only).
- **Scope ladder.** Session-scoped first (precedent: ADR 0021 skill picks),
  then project-scoped, then global — each step requires explicit human approval
  with a rollback path.
- **Measurement before promotion.** No proposal is promoted without an external
  judge (not self-graded), a held-out test set, fixed seeds, and safety canaries.
  Probe evidence references session log records by digest (ADR 0022), never a
  parallel store.
- **Probes are sessions.** Probing uses the existing session fork infrastructure
  (ADR 0022). The app server grows no competing probe scheduler or work queue
  (ADR 0002). Each probe is an ordinary session in its own store.

## Rationale

Three external reviews of the initial plan converged on the same fatal flaws:
an 8-component equal-editability model let the loop edit its own constraints
(self-escalation), a parallel file tree created a second source of truth
(ADR 0001), and the loop had no measurement discipline (no judge, no seeds, no
held-out set). The tiered model and frozen meta-layer fix the safety issues;
the snapshot/proposal artifact pair avoids a second representation; the
measurement-first rule prevents noise from being promoted as improvement.

Harness2's publishable result came from its discipline (fixed benchmarks,
external judge, seeds, budgets), not just its loop. Freehand's result came from
removing presets for frontier models. Vibex combines them: PPC optimizes
content, then a distillation phase (the `persistent-ppc-freehand` level) tests
whether removing presets helps for the specific model in use.

## Agent Guidance

- Never put guardrails, runtime, loop code, or budgets in the editable set.
- Proposals lower to `HarnessConfigUpdate` or text patches — never parse
  human-readable diffs back.
- Record the effective harness (assembled prompt hash, resolved tool list,
  model version, variant digest) in every probe's evidence.
- Use `experiments/resolve.py`'s `digest()` for variant provenance, not a new
  hash.
- Probe evidence lives in the session log (ADR 0022) plus a sidecar verdict.
- Instrument every loop event per ADR 0008: proposal created, probe started,
  probe completed, accepted, rejected, promoted.

## Flag To User When

- A proposal touches permissions, sandbox rules, hooks, connectors, config
  schema, or telemetry — these are structurally rejected, not reviewed.
- A user asks to enable global-scope optimization — requires explicit approval
  and a rollback plan.
- The optimizer model tier is below frontier — Freehand's crossover means
  first-party harnesses may win; measure before assuming.
