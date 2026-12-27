# 0026 File-Based PPC Loop (Supersedes ADR 0025's RPC Model)

## Decision

The PPC loop is redesigned from an RPC-driven, in-memory, fork-based model
(ADR 0025) to a **file-based, process-isolated, judge-scored** model following
the pi-harness2 architecture. ADR 0025's RPC model is superseded: three
independent code reviews confirmed it was fundamentally unsafe (fabricated
probe results, bypassable static gate, probe mutates live config, no real
human approval, text_patch never applied).

### Separation of Concerns

**Thinking picker** (in `/model` screen) — prompt variations only:
- `low`, `medium`, `high`, `max` — standard effort levels (unchanged)
- `persistent` — `cli_autonomous` prompt (todo curation + autonomy instructions)
- `persistent-freehand` — `cli_freehand` compact prompt

**PPC loop** — entirely separate, accessed via `/h2:*` slash commands.
Not in the thinking picker. Not tied to any thinking level. The user runs
`/h2:run <task>` explicitly when they want harness optimization.

### Core Principles

1. **File tree as unit of change.** The harness is a directory of files
   (`$VIBE_HOME/harness/`, i.e. `~/.vibex/` in Vibex), not RPC parameters. Proposals are whole-file
   replacements (`""` = delete, omitted = inherit). No `text_patch` diff
   format — it was never implementable through the config write channel.

2. **Fresh processes for probes.** Probes spawn a new headless app server
   process with the candidate harness mounted, run a real turn, measure
   output. No session forks — forks share the live config file.

3. **LLM judge for scoring.** A separate model call reads the probe
   trajectory and returns `{verdict: pass|partial|fail|unavailable,
   score: [0,1], evidence: [...]}`. `unavailable` is an exclusion marker,
   never a zero. No hardcoded `safety=True`.

4. **Structural approval.** Runs write only to `$VIBE_HOME/ppc/runs/<id>/`.
   Adoption requires a user-typed `/ppc adopt <run-id>` slash command —
   the only path to the live harness. Atomic directory swap with backup.

5. **Everything on disk.** `ledger.jsonl` (audit), `runs/<id>/` (artifacts),
   `library/` (lessons). No in-memory state dicts.

6. **Sandbox mandatory.** Probes refuse to run without a sandbox
   (bubblewrap/seatbelt). Env is allowlist-scrubbed.

### Directory Layout

```
$VIBE_HOME/ (~/.vibex/ in Vibex)
├── harness/                    ← LIVE harness (never touched by runs)
│   ├── systemprompt.md         ← always-on: system prompt
│   ├── guardrails.md           ← always-on: safety rules (FROZEN)
│   ├── tool_guidance.md        ← always-on: tool descriptions
│   ├── skills/<name>/SKILL.md  ← on-demand: skill bodies
│   └── sub_agents/<name>/AGENT.md ← on-demand: subagent configs
│
├── ppc/
│   ├── runs/<run-id>/
│   │   ├── final/              ← composed candidate tree (staged)
│   │   ├── stream.jsonl        ← probe trajectory
│   │   ├── report.md           ← human-readable summary
│   │   └── stages.json         ← per-stage results
│   ├── library/<task-slug>/    ← lessons + adopted snapshots
│   └── ledger.jsonl            ← one JSON line per stage (audit)
│
├── config.toml                 ← original vibe config (unchanged)
└── config_vibex.toml           ← vibex overlay (unchanged)
```

### Editable Surface (deny-by-default allowlist)

| Component | Path | Tier |
|---|---|---|
| System prompt | `systemprompt.md` | Auto |
| Tool guidance | `tool_guidance.md` | Auto |
| Skill bodies | `skills/<name>/SKILL.md` | Auto |
| Tool definitions | `tools/<name>.json` | Gated (force=true) |
| Subagent configs | `sub_agents/<name>/AGENT.md` | Gated (force=true) |
| Guardrails | `guardrails.md` | **FROZEN** |
| Loop code | `ppc/` | **FROZEN** |
| Config schema | `config*.toml` | **FROZEN** |

### Loop Phases

```
/h2:run <task>
  │
  ├─ PROPOSE: headless call returns {"edits": {"<path>": "<content>"}}
  │   └─ validate: path containment, surface membership, size caps
  │   └─ one retry with violation feedback
  │
  ├─ PROBE: for each candidate:
  │   ├─ mkdtemp workspace → stage candidate tree
  │   ├─ spawn headless app server with --harness-dir <workspace>
  │   ├─ run one real turn on the task
  │   ├─ render trajectory from JSONL stream
  │   ├─ LLM judge scores trajectory → {verdict, score, evidence}
  │   ├─ meter cost from usage events
  │   └─ rmSync workspace (always, in finally)
  │
  ├─ COMPOSE: anonymized candidates → LLM merges top-k into one tree
  │
  └─ REFLECT: extract lessons → library/<task-slug>/

/h2:adopt <run-id>          ← USER-TYPED, the only path to live
  ├─ backup live harness → harness.bak-<run-id>
  ├─ atomic swap: stage sibling dir → rename → restore on failure
  └─ record in ledger.jsonl
```

### Slash Commands

| Command | Action |
|---|---|
| `/h2:run <task>` | Run optimization loop on a task |
| `/h2:adopt <run-id>` | Adopt a run's results (backup + atomic swap) |
| `/h2:reset [backup-id]` | Restore from backup or factory defaults |
| `/h2:save <name>` | Snapshot current live harness as named save |
| `/h2:load <name>` | Load a named save (backup current first) |
| `/h2:list` | List runs, saves, and backups |
| `/h2:status` | Show current harness digest + active level |
| `/h2:report <run-id>` | Show run report (scores, trajectories) |

### Save / Reset Model

```
$VIBE_HOME/ (~/.vibex/ in Vibex)
├── harness/                  ← LIVE (what sessions use)
├── harness.bak-<run-id>/     ← auto-backup before each adopt
├── harness.bak-manual/       ← backup before manual reset/load
├── saves/
│   ├── <name>/               ← user-named snapshots via /h2:save
│   └── _factory/             ← original defaults (read-only, never overwritten)
└── ppc/
    ├── runs/<run-id>/
    ├── library/
    └── ledger.jsonl
```

- **`/h2:save <name>`** copies `harness/` → `saves/<name>/`. Named saves persist
  across sessions. Loading a save backs up the current live harness first.
- **`/h2:reset`** with no args restores from `saves/_factory/` (original
  defaults). With a backup-id, restores from `harness.bak-<id>/`.
- **`/h2:load <name>`** copies `saves/<name>/` → `harness/` (backs up current
  first as `harness.bak-manual/`).
- The `_factory/` directory is created on first `/h2:init` and never modified.
- Every mutate operation (adopt, load, reset) creates a timestamped backup
  before swapping, so any state is recoverable.

### What This Fixes (from the 3-reviewer audit)

| P0 Issue | ADR 0025 (RPC) | ADR 0026 (File-based) |
|---|---|---|
| text_patch never applied | Diff format, no write channel | Whole-file replace via filesystem |
| Fabricated probe results | Hardcoded safety/success/cost | LLM judge + real turn + metered cost |
| Static gate bypassable | Prefix matching, fake frozen keys | Path containment + surface allowlist on files |
| Probe mutates live config | Fork shares config file | Fresh process, ephemeral workspace |
| No human approval | Client-set `force` flag | User-typed `/h2:adopt` command |
| In-memory state leaks | Dict on AppServer | Everything on disk, per-run directories |
| No sandbox | None | Mandatory bubblewrap/seatbelt |

### Relationship to Existing Infrastructure

- **Config system**: The live `harness/` directory is read at session start
  and assembled into the system prompt. `config_vibex.toml` overlay is
  unchanged — it controls which vibex level is active, not harness content.
- **Session model**: Probes are fresh app server processes, not sessions.
  They don't appear in the session list. Their trajectories are stored as
  JSONL in the run directory.
- **Telemetry**: Every stage emits events per ADR 0008 (proposal created,
  probe started/completed, judge scored, adopted).
- **Permissions**: The probe process runs with `--approve` (auto-approve
  tools) inside the sandbox. Safety comes from the sandbox, not from
  interactive approval.

## Rationale

ADR 0025's RPC model was architecturally wrong for harness optimization.
RPCs operate on live session state; harness optimization needs isolation.
The pi-harness2 model (file tree + fresh processes + LLM judge + structural
approval) solves every P0 issue by construction, not by patching.

The file-based model also aligns with ADR 0001 (architecture principles):
the filesystem is the existing source of truth for prompts and skills.
No parallel representation, no second store.

## Agent Guidance

- Never put guardrails, loop code, config schema, or budgets in the editable set.
- Proposals are whole-file JSON edits — never parse human-readable diffs.
- `unavailable` judge verdicts are excluded from selection, never scored as 0.
- Probe workspaces are always destroyed, success or failure.
- Adoption is always a user-typed command with backup and atomic swap.
- Instrument every loop event per ADR 0008.

## Flag To User When

- A proposal touches guardrails, loop code, or config schema — structurally
  rejected, not reviewed.
- A user asks to enable global-scope optimization — requires explicit approval.
- Probe sandbox is not configured — probes are refused until it is.
