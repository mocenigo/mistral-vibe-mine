# Vibex: persistence, freehand, and the harness2 loop

Vibex is a fork of Mistral Vibe that runs beside it. The `vibex` binary sets
`VIBEX_MODE=1` and `VIBE_HOME=~/.vibex`, so its config, harness, and logs live
apart from vibe's `~/.vibe`. Session logs are the exception: both apps share
`~/.vibe/logs/session`, so a session started in one is resumable from the
other. Global skills are shared too: Vibex reads `~/.vibex/skills` first, then
`~/.vibe/skills`, then `~/.agents/skills`. The first skill with a given name
wins, so a Vibex-specific skill overrides its shared namesake. Plain vibe keeps
its existing discovery paths. Persistence levels in the thinking picker,
non-blocking user questions, and the harness2 (`/h2`) file-based harness layer
sit on top of stock vibe. This document describes each and how they interact.

## Persistence — the `persistent` level

`persistent` is a row in the thinking picker, next to low/medium/high/max. It
is a prompt choice, not an effort level: picking it selects the `cli_autonomous`
system prompt and stores the level. No base thinking level has to be set first.

The prompt (`vibe/core/prompts/cli_autonomous.md`) instructs long-horizon
autonomous work:

- **Decide, don't ask.** Make project decisions yourself; backtrack when a
  decision proves wrong; explore alternatives in parallel with subagents.
  Authorization stays with the approval settings — autonomy governs decisions
  inside those bounds, never the bounds themselves.
- **Todo curation.** Keep the todo list current across sub-tasks; re-read it
  periodically; add new sub-tasks immediately; remove items only when complete.
- **Recover without looping.** After two failures of one approach, change
  strategy materially or report the precise blocker.
- **Resume across interruptions.** Preserve objective, constraints, completed
  work, and the next unresolved step through compaction.

It runs at `high` effort by default.

## Freehand — the `persistent-freehand` level

`persistent-freehand` selects `cli_freehand`, a minimal-framework prompt
inspired by the Freehand harness (arXiv 2612.02442): the harness describes the
loop in a few lines, states two non-overridable rules (blast radius,
authorization), and otherwise decides nothing for the model — how to approach
the task, use context, and organize work are the model's to manage. It runs at
`medium` effort by default.

## Shared mechanics of the two levels

Both levels behave identically apart from their prompt and default effort:

- **Durable plans and recovery.** Both prompts require every plan to be saved
  explicitly in the session scratchpad as `plan.md` and updated as work
  progresses. After compaction, summarization, resume or restart, rewind,
  session move or fork, agent or model switch, or context truncation, the model
  uses the same scratchpad list/read mechanism to recover the plan. Recovery
  continues from the saved state; it does not restart the plan or replay
  completed steps. Chat history and the todo list alone are not sufficient.
- **Plan curation.** The saved plan and todo list stay synchronized. Before
  removing or completing a step, the model double-checks that it is completed
  or superseded, is not part of a loop or repeated workflow, and will not be
  useful later. Pending, blocked, recurrent, verification, and other useful
  steps remain in the plan.
- **Effort retuning.** Left/right arrows on a level row cycle the effort
  through the active model's own levels; the change is sent when you press
  Enter. The row shows `[effort]` and a `(default)` marker that disappears
  off-default; the footer gains a "change level" hint on those rows only.
- **Resolution order.** The effort a level runs at is the picker's arrow
  choice, then the stored override, then the level's default — clamped to the
  levels the active model accepts, so an unsupported effort can never 400 a
  later call.
- **Stored state.** A pick writes `system_prompt_id`, `vibex_level`, the
  effort override (`vibex_persistent_effort` / `vibex_freehand_effort`, empty
  string meaning "the default"), and the active model's `thinking`. A saved
  pick writes these to `config_vibex.toml` and also pins the effort in the
  session's overrides layer, so the session keeps running what you picked;
  a session-only pick writes everything to that overrides layer instead.
  Switching back to a standard effort removes the level's keys and the
  per-model `thinking` writes from both layers, revealing the user's own
  config values rather than overwriting them.
- **Status line.** The title shows the level with the effort it actually runs
  at — `Model[persistent, high]` — and follows the effort if it changes later.
- **Model picks.** A `/model` pick that also chooses a level applies both: the
  model switches first, then the level's clamped effort lands on the new model.
- **Picks during a running turn.** A pick committed mid-turn is held until
  the turn ends; the title keeps showing the running turn's model until then,
  and the new effort applies from the next turn.

### Subagent coordination

While a persistent session is active, the main agent classifies each direct
subagent as working/starting, complete with accepted output, output pending,
idle incomplete, or a special state: failed, interrupted, deleting,
tombstone, missing, unknown, orphaned, or status-read failure. Checks run on
notifications, wait timeouts, phase boundaries, before recovery, and before
turn end rather than through tight polling.

The session scratchpad's `plan.md` is the per-child registry; the todo list
tracks coarse phases only. Each assignment records its stable ID, root
session, child attempt, deliverable, mechanical acceptance check, result
state, outcome generation when known, and inherited recovery budget. Each
child keeps `progress.md` in its own scratchpad with touched paths, done and
pending work, and deliverable location. Status, continuation, and revision
messages tell the child to restate delivered results rather than redo them,
or continue from `progress.md` and return the deliverable.

Recovery is bounded. Idle alone never justifies respawning: the parent waits
once, records an unknown outcome, and sends one status/restate request.
Running children are awaited. Interruption requires positive evidence or an
exhausted wait budget, and replacement requires a terminal state, an outcome
read, and an acceptance check against the workspace. Each assignment allows
at most three child-directed actions, inherited by replacements, and at most
one action per child path and outcome generation. Only tool timeouts and
transient network failures are retryable by default; sandbox or policy
refusals are not.

Before turn end, unresolved assignments get bounded 60-second wait slices,
ten by default. At the cap, children keep running, the parent records a
parked state, and reports the last state, error, budget, and next action.

This is best-effort coordination while the main agent is active. It is not a
hard watchdog and does not guarantee unattended recovery after the parent
stops. Because prompts lead the protocol, its effectiveness depends on model
behavior rather than a deterministic runtime guarantee.

## Non-blocking questions

Every thinking level can use `ask_user_question_async`. The call returns
immediately with a callback ID, so the root agent can continue independent
work. Its tool instructions require a durable record of the callback and its
dependent steps, prohibit polling or repeating a pending call, and limit the
later answer turn to work that depended on that answer. Subagents cannot ask
the user. A step gated on an answer must use blocking `ask_user_question`.

In the CLI, up to 64 pending questions collect in a one-row tray above the
composer. `Shift+Left` opens the oldest; the normal composer remains usable
until then. Number keys answer options only while that question is open.
Answering or pressing `Esc` returns to the composer without automatically
opening another question. An answer or cancellation resumes dependent work
through the prompt queue, and identical answer retries do not duplicate turns.

Pending questions keep their callback IDs across normal turn end and Runtime
restart. A resolution from another client removes the question from the tray.
Headless runs disable both question tools because they have no interactive
user. These guarantees cover callback delivery and recovery; the model still
has to follow the tool instructions about independent and dependent work.

## Harness2 — the `/h2` commands

The harness is a directory of prompt files under `~/.vibex/harness/`:
`systemprompt.md`, `tool_guidance.md`, `guardrails.md` (frozen — readable,
never editable by the loop), `skills/`, and `sub_agents/`. Whole-file
replacement, a deny-by-default surface, per-file and total size caps, content
digests, staged swaps with rollback on failure, and an append-only ledger at
`~/.vibex/ppc/ledger.jsonl`. Mutations serialize across processes through
`.harness.lock`; a crash during a swap leaves the previous tree visible as a
`harness.bak-*` backup.

| Command | Effect |
| --- | --- |
| `/h2 init` | Build the harness from the current prompts into a read-only factory at `saves/_factory/` |
| `/h2 status` | Live digest, size, whether it matches the factory |
| `/h2 save <name>` | Snapshot the live harness as a named save |
| `/h2 load <name\|digest>` | Load a save or backup by name or unique digest prefix; backs up the current harness first |
| `/h2 reset [name\|digest]` | Restore a snapshot, or factory defaults with no argument |
| `/h2 list` | List saves, backups, and runs |
| `/h2 run <task>` | Run the optimization loop (below) |
| `/h2 adopt <run-id>` | Swap a run's winner into the live harness, with a backup |
| `/h2 report <run-id>` | Show a run's stages, ledger entries, and final digest |

### The optimization loop (`/h2 run <task>`)

1. **Propose.** A headless `vibex --prompt-file` call asks a proposer model for candidate
   harnesses — whole-file edit sets, `""` meaning delete; three by default,
   one to eight.
2. **Gate.** Each candidate is validated: frozen files untouched, paths inside
   the surface, size caps. Failures are recorded and the candidate is excluded.
3. **Probe.** Each surviving candidate runs as a real headless session with the
   candidate mounted via `VIBE_HARNESS_DIR`; its sessions are written beside
   the run's artifacts (`VIBE_SESSION_LOG_DIR`), not the shared store. Cost is
   capped per probe.
4. **Judge.** A headless judge scores the probe's rendered trajectory
   (verdict, score, verbatim evidence).
5. **Select.** The highest-scoring candidate that passed or partially passed
   becomes the run's `final/`. Nothing is live yet.

Runs write to `~/.vibex/ppc/runs/<run-id>/` with a `stages.json`, clean
per-candidate snapshots, separate artifacts under `artifacts/<candidate-id>/`,
and ledger entries. The loop emits `ppc_proposal`, `ppc_probe`, and
`ppc_decision` telemetry, and `/h2 adopt` emits `ppc_proposal_adopted`; a
telemetry failure degrades to an uninstrumented run, never a failed one.

**Adoption is always explicit.** `/h2 adopt <run-id>` swaps the winner into the
live harness atomically, after backing up the current one to
`harness.bak-adopt-<run-id>-<timestamp>`. Until you type it, the loop has
changed nothing your sessions run.

## How the three combine

The levels and the harness both feed the system prompt, and the harness wins
when it exists. The precedence in `load_system_prompt`:

1. `VIBE_HARNESS_DIR` — set by the loop for probes; the candidate harness.
2. The live harness under `VIBE_HOME` (`~/.vibex/harness` for vibex,
   `~/.vibe/harness` for plain vibe) — when initialized (`systemprompt.md`
   present). Its files are composed: system prompt, then non-empty tool
   guidance, then guardrails.
3. The built-in prompt for the configured `system_prompt_id` — including the
   two persistence levels' prompts.

Consequences worth knowing:

- **Levels without a harness.** Picking `persistent` or `persistent-freehand`
  selects that level's built-in prompt, exactly as described above.
- **Levels with an initialized harness.** The harness composition is returned
  for every prompt id — including the levels'. The level still governs the
  effort, the stored state, and the status-line label, but the prompt text
  comes from the harness. To return to the built-in level prompts, remove
  `~/.vibex/harness` (there is no `/h2` command that deletes it).
- **`/h2 init` while a level is active** snapshots the currently active prompt
  as the harness's `systemprompt.md` — so initializing while `persistent` is
  selected seeds the harness with `cli_autonomous`, and the loop then optimizes
  from there.
- **Probes and judges** run headless with `VIBEX_MODE=1` and an explicit
  API-key allowlist built from the configured providers (plus proxy, CA, and
  locale variables), not the whole parent environment: a probe's prompt is
  its candidate harness; the proposer and judge calls see the live harness as
  their system prompt when one is initialized, with their instructions
  prepended as the user message.
- **`/h2 adopt` changes what every later session runs**, at any level — the
  adopted harness is the prompt until you load, reset, or remove it.

A practical workflow: run `persistent` for long autonomous work, `/h2 init` to
snapshot its prompt, `/h2 run "<task>"` to generate and probe variants, inspect
with `/h2 report <run-id>`, and `/h2 adopt <run-id>` only when the evidence
convinces you. `/h2 reset` returns to the factory at any time.

## Configuration reference

| Key / variable | Meaning |
| --- | --- |
| `vibex_level` | The active persistence level (`persistent`, `persistent-freehand`, or empty) |
| `vibex_persistent_effort` | Effort override for `persistent`; empty means its default (`high`) |
| `vibex_freehand_effort` | Effort override for `persistent-freehand`; empty means `medium` |
| `config_vibex.toml` | Vibex-only config overlay above `config.toml`; saved persistence picks write here and also pin the effort in the session's overrides layer, session-only picks write to the overrides layer only |
| `VIBEX_MODE=1` | Marks a vibex process: picker levels and vibex config layer. Set unconditionally by the vibex entry points; plain `vibe` clears a leaked value. A live harness applies in both modes |
| `VIBEX_ENTRYPOINT=1` | Set by the vibex entry points so the inner launcher can tell a vibex launch from a leaked `VIBEX_MODE` |
| `VIBE_HOME` | `~/.vibex` for vibex; holds config, harness, saves, ppc runs, logs |
| `VIBE_HARNESS_DIR` | Mounts a candidate harness for one headless probe |
| `VIBE_SESSION_LOG_DIR` | Redirects one process's session logs (used by probes) |

Layout under `~/.vibex/`: `config.toml`, `config_vibex.toml`, `harness/`
(live), `saves/` (named snapshots and `_factory/`), `harness.bak-*` (backups),
`ppc/runs/<run-id>/` (run artifacts), `ppc/ledger.jsonl` (audit log).
