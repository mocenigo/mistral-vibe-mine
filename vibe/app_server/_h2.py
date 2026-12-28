"""File-based harness management for Vibex PPC loop (ADR 0026).

The harness is a directory of files under the active VIBE_HOME (~/.vibex/ when
running as Vibex, ~/.vibe/ in plain vibe): VIBE_HOME/harness/. This module provides
pure filesystem operations: init, save, load, reset, list, status.

Design principles (from pi-harness2):
- Whole-file replacement, not diff patches
- Every mutate operation backs up first
- Factory defaults are read-only
- Atomic swaps with rollback on failure
- Everything on disk, no in-memory state
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

from vibe.app_server._h2_sandbox import H2Sandbox
from vibe.utils.file_lock import exclusive_file_lock
from vibe.utils.platform import is_windows

# ─── Paths ────────────────────────────────────────────────────────────────


def harness_dir(vibe_home: Path) -> Path:
    """Live harness directory — what sessions use."""
    return vibe_home / "harness"


def saves_dir(vibe_home: Path) -> Path:
    """Named snapshots directory."""
    return vibe_home / "saves"


def factory_dir(vibe_home: Path) -> Path:
    """Read-only factory defaults."""
    return saves_dir(vibe_home) / "_factory"


def ppc_dir(vibe_home: Path) -> Path:
    """PPC run artifacts and ledger."""
    return vibe_home / "ppc"


def runs_dir(vibe_home: Path) -> Path:
    return ppc_dir(vibe_home) / "runs"


def library_dir(vibe_home: Path) -> Path:
    return ppc_dir(vibe_home) / "library"


def ledger_path(vibe_home: Path) -> Path:
    return ppc_dir(vibe_home) / "ledger.jsonl"


def backup_dir(vibe_home: Path, tag: str) -> Path:
    """Timestamped backup directory.

    Microsecond resolution: two mutations in the same second must not share
    a backup directory — the second would skip its copy (the directory
    exists) and its rollback point would hold the first mutation's content.
    """
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    return vibe_home / f"harness.bak-{tag}-{ts}"


# Threads serialize here; harness_mutation_lock adds the cross-process file lock.
HARNESS_MUTATION_LOCK = threading.Lock()


@contextmanager
def harness_mutation_lock(vibe_home: Path) -> Iterator[None]:
    """Serialize a harness mutation across threads and app-server processes."""
    with HARNESS_MUTATION_LOCK, exclusive_file_lock(harness_dir(vibe_home)):
        yield


# ─── Harness file surface (deny-by-default allowlist) ────────────────────

# Files that make up the harness. Only these can be read/written.
HARNESS_SURFACE: frozenset[str] = frozenset({
    "systemprompt.md",
    "tool_guidance.md",
    "guardrails.md",  # FROZEN — readable but never writable via PPC
    "skills",
    "sub_agents",
})

# Files that are structurally frozen — never editable by the PPC loop.
FROZEN_FILES: frozenset[str] = frozenset({"guardrails.md"})

# Maximum size per file (bytes).
MAX_FILE_SIZE = 24_000

# Maximum total harness size (bytes).
MAX_TOTAL_SIZE = 100_000


# ─── Data types ──────────────────────────────────────────────────────────


@dataclass
class HarnessFile:
    """One file in the harness tree."""

    path: str  # relative path within harness/
    content: str
    size: int


@dataclass
class HarnessSnapshot:
    """A complete snapshot of the harness directory."""

    files: dict[str, str]  # relpath → content
    digest: str  # SHA-256 of sorted (path, content) pairs
    total_size: int

    @classmethod
    def from_dir(cls, directory: Path) -> HarnessSnapshot:
        """Read all files from a harness directory."""
        files: dict[str, str] = {}
        total = 0
        if directory.is_dir():
            for p in sorted(directory.rglob("*")):
                if p.is_file():
                    rel = str(p.relative_to(directory))
                    content = p.read_text(encoding="utf-8")
                    files[rel] = content
                    total += len(content.encode("utf-8"))
        digest = _compute_digest(files)
        return cls(files=files, digest=digest, total_size=total)


@dataclass
class H2Result:
    """Result of an h2 operation."""

    ok: bool
    message: str
    data: dict[str, Any] = field(default_factory=dict)


# ─── Digest ──────────────────────────────────────────────────────────────


def _compute_digest(files: dict[str, str]) -> str:
    """SHA-256 of sorted (path, content) pairs."""
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode())
        h.update(b"\x00")
        h.update(files[path].encode())
        h.update(b"\x00")
    return h.hexdigest()[:16]


# ─── Validation ──────────────────────────────────────────────────────────


def validate_harness_path(relpath: str) -> str | None:
    """Validate a harness-relative path for full snapshots: surface only.

    FROZEN files are part of the harness: init writes them, saves carry them,
    and swaps accept them. Frozen-ness rejects only *proposals*
    (:func:`validate_proposal_path`), which may never edit them.
    """
    if not relpath or relpath.startswith("/") or ".." in relpath:
        return f"Invalid path: {relpath!r}"
    top = relpath.split("/")[0]
    if top not in HARNESS_SURFACE:
        return f"Path {relpath!r} not in harness surface"
    return None


def validate_proposal_path(relpath: str) -> str | None:
    """Validate a path a PPC proposal may edit: surface minus frozen files."""
    err = validate_harness_path(relpath)
    if err:
        return err
    if relpath in FROZEN_FILES:
        return f"Path {relpath!r} is frozen"
    return None


def validate_harness_files(files: dict[str, str]) -> list[str]:
    """Validate a complete harness file set. Returns list of errors."""
    errors: list[str] = []
    total = 0
    for path, content in files.items():
        err = validate_harness_path(path)
        if err:
            errors.append(err)
            continue
        size = len(content.encode("utf-8"))
        if size > MAX_FILE_SIZE:
            errors.append(f"{path}: {size} bytes exceeds {MAX_FILE_SIZE} cap")
        total += size
    if total > MAX_TOTAL_SIZE:
        errors.append(f"Total {total} bytes exceeds {MAX_TOTAL_SIZE} cap")
    return errors


# ─── Core operations ─────────────────────────────────────────────────────


def h2_init(vibe_home: Path, source_prompts: dict[str, str]) -> H2Result:
    """Initialize the harness directory from source prompts.

    Creates:
    - VIBE_HOME/harness/ with initial files
    - VIBE_HOME/saves/_factory/ with read-only defaults, only when absent
    - VIBE_HOME/ppc/ directory structure
    """
    with harness_mutation_lock(vibe_home):
        hd = harness_dir(vibe_home)
        fd = factory_dir(vibe_home)

        if hd.exists() and any(hd.iterdir()):
            return H2Result(
                ok=False,
                message="Harness already initialized. Use /h2 reset to restore factory defaults.",
            )

        write_factory = not fd.exists() or not any(fd.iterdir())
        hd.mkdir(parents=True, exist_ok=True)
        fd.mkdir(parents=True, exist_ok=True)
        runs_dir(vibe_home).mkdir(parents=True, exist_ok=True)
        library_dir(vibe_home).mkdir(parents=True, exist_ok=True)

        # A file over the size cap is skipped: written, it would make the
        # factory impossible to re-load (every swap validates the same cap).
        skipped: list[str] = []
        bases = (hd, fd) if write_factory else (hd,)
        for relpath, content in source_prompts.items():
            err = validate_harness_path(relpath)
            if err or len(content.encode("utf-8")) > MAX_FILE_SIZE:
                if err is None:
                    skipped.append(relpath)
                continue  # Skip invalid or oversized paths during init
            for base in bases:
                dest = base / relpath
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")

        _ledger_append(vibe_home, {"op": "init", "files": list(source_prompts.keys())})

        snap = HarnessSnapshot.from_dir(hd)
        note = f" (skipped as oversized: {', '.join(skipped)})" if skipped else ""
        return H2Result(
            ok=True,
            message=(
                f"Initialized harness with {len(snap.files)} files "
                f"(digest: {snap.digest}){note}"
            ),
            data={"digest": snap.digest, "files": list(snap.files.keys())},
        )


def h2_status(vibe_home: Path) -> H2Result:
    """Show current harness status."""
    hd = harness_dir(vibe_home)
    if not hd.exists():
        return H2Result(
            ok=False, message="Harness not initialized. Run /h2 init first."
        )

    snap = HarnessSnapshot.from_dir(hd)
    factory = HarnessSnapshot.from_dir(factory_dir(vibe_home))

    saves = []
    sd = saves_dir(vibe_home)
    if sd.is_dir():
        saves = [d.name for d in sd.iterdir() if d.is_dir() and d.name != "_factory"]

    backups = []
    for d in vibe_home.iterdir():
        if d.is_dir() and d.name.startswith("harness.bak-"):
            backups.append(d.name)

    return H2Result(
        ok=True,
        message="Harness status",
        data={
            "digest": snap.digest,
            "files": list(snap.files.keys()),
            "total_size": snap.total_size,
            "factory_digest": factory.digest,
            "matches_factory": snap.digest == factory.digest,
            "saves": sorted(saves),
            "backups": sorted(backups),
        },
    )


def h2_save(vibe_home: Path, name: str) -> H2Result:
    """Snapshot the current live harness as a named save."""
    if not name or name.startswith("_") or "/" in name or ".." in name:
        return H2Result(ok=False, message=f"Invalid save name: {name!r}")

    with harness_mutation_lock(vibe_home):
        hd = harness_dir(vibe_home)
        if not hd.exists():
            return H2Result(ok=False, message="Harness not initialized.")

        dest = saves_dir(vibe_home) / name
        if dest.exists():
            return H2Result(ok=False, message=f"Save {name!r} already exists.")

        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(hd, dest)

        snap = HarnessSnapshot.from_dir(dest)
        _ledger_append(vibe_home, {"op": "save", "name": name, "digest": snap.digest})

        return H2Result(
            ok=True,
            message=f"Saved harness as {name!r} (digest: {snap.digest})",
            data={"name": name, "digest": snap.digest},
        )


# ─── Resolvers ────────────────────────────────────────────────────────────


# Minimum length of a digest prefix accepted by resolvers.
MIN_DIGEST_PREFIX = 4
# References are single path components, never long strings.
MAX_REF_LEN = 128

# References are single path components: names, backup names, or digest
# prefixes. Anything that could escape a directory is rejected up front.
_INVALID_REF_CHARS = ("/", "\\", "\x00", ":")


def validate_ref(ref: str) -> str | None:
    """Return an error for a save/backup reference, or None when usable."""
    if not ref or ref.startswith(".") or ref.startswith("-"):
        return f"Invalid reference: {ref!r}"
    if any(ch in ref for ch in _INVALID_REF_CHARS):
        return f"Invalid reference: {ref!r}"
    if len(ref) > MAX_REF_LEN:
        return f"Invalid reference: {ref!r} (too long)"
    return None


def validate_run_id(run_id: str) -> str | None:
    """Return an error for a run id, or None when it matches the run-<hex> form."""
    if not re.fullmatch(r"run-[0-9a-f]{1,32}", run_id):
        return f"Invalid run id: {run_id!r}"
    return None


class AmbiguousSnapshotError(ValueError):
    """A digest prefix names more than one save or backup."""


def _resolve_snapshot(vibe_home: Path, ref: str) -> Path | None:
    """Resolve a save or backup by name, backup name, or digest prefix."""
    if validate_ref(ref):
        return None
    # Direct save name (includes _factory)
    src = saves_dir(vibe_home) / ref
    if src.is_dir():
        return src
    # Backup name, with or without the harness.bak- prefix
    bak = vibe_home / (ref if ref.startswith("harness.bak-") else f"harness.bak-{ref}")
    if bak.is_dir():
        return bak
    # Digest prefix across saves and backups
    if len(ref) >= MIN_DIGEST_PREFIX:
        candidates: list[Path] = []
        sd = saves_dir(vibe_home)
        if sd.is_dir():
            candidates += [d for d in sd.iterdir() if d.is_dir()]
        candidates += [
            d
            for d in vibe_home.iterdir()
            if d.is_dir() and d.name.startswith("harness.bak-")
        ]
        matches = [
            d
            for d in sorted(candidates)
            if HarnessSnapshot.from_dir(d).digest.startswith(ref)
        ]
        if len(matches) > 1:
            names = ", ".join(d.name for d in matches)
            raise AmbiguousSnapshotError(
                f"Reference {ref!r} is ambiguous; matches: {names}"
            )
        if matches:
            return matches[0]
    return None


def h2_load(vibe_home: Path, ref: str) -> H2Result:
    """Load a save or backup (by name or digest) into the live harness. Backs up current first."""
    try:
        src = _resolve_snapshot(vibe_home, ref)
    except AmbiguousSnapshotError as exc:
        return H2Result(ok=False, message=str(exc))
    if src is None:
        return H2Result(
            ok=False,
            message=f"Save or backup {ref!r} not found. Use a name or digest from /h2 list.",
        )
    name = src.name

    hd = harness_dir(vibe_home)

    with harness_mutation_lock(vibe_home):
        # Back up the current live harness before the swap.
        backup = backup_dir(vibe_home, "manual")
        if hd.exists():
            shutil.copytree(hd, backup)

        # Atomic swap: stage → rename
        return _atomic_swap(vibe_home, src, hd, f"load:{name}")


def h2_reset(vibe_home: Path, backup_id: str | None = None) -> H2Result:
    """Reset harness to factory defaults or restore a specific save/backup (name or digest)."""
    hd = harness_dir(vibe_home)

    if backup_id:
        try:
            src = _resolve_snapshot(vibe_home, backup_id)
        except AmbiguousSnapshotError as exc:
            return H2Result(ok=False, message=str(exc))
        if src is None:
            return H2Result(
                ok=False,
                message=f"Backup {backup_id!r} not found. Use a name or digest from /h2 list.",
            )
    else:
        src = factory_dir(vibe_home)
        if not src.is_dir():
            return H2Result(
                ok=False, message="Factory defaults not found. Run /h2 init first."
            )

    with harness_mutation_lock(vibe_home):
        # Back up the current live harness before the reset.
        backup = backup_dir(vibe_home, "pre-reset")
        if hd.exists():
            shutil.copytree(hd, backup)

        return _atomic_swap(vibe_home, src, hd, f"reset:{backup_id or 'factory'}")


def h2_list(vibe_home: Path) -> H2Result:
    """List all saves, backups, and runs."""
    saves = []
    sd = saves_dir(vibe_home)
    if sd.is_dir():
        for d in sorted(sd.iterdir()):
            if d.is_dir():
                snap = HarnessSnapshot.from_dir(d)
                saves.append({
                    "name": d.name,
                    "digest": snap.digest,
                    "files": len(snap.files),
                })

    backups = []
    for d in sorted(vibe_home.iterdir()):
        if d.is_dir() and d.name.startswith("harness.bak-"):
            snap = HarnessSnapshot.from_dir(d)
            backups.append({"name": d.name, "digest": snap.digest})

    runs = []
    rd = runs_dir(vibe_home)
    if rd.is_dir():
        for d in sorted(rd.iterdir()):
            if d.is_dir():
                runs.append(d.name)

    return H2Result(
        ok=True,
        message="H2 inventory",
        data={"saves": saves, "backups": backups, "runs": runs},
    )


# ─── Atomic swap ─────────────────────────────────────────────────────────


def _atomic_swap(vibe_home: Path, src: Path, dest: Path, tag: str) -> H2Result:
    """Atomically replace dest with src contents. Rollback on failure.

    The two renames are not crash-atomic as a pair: a crash between them
    leaves dest missing and the previous content in a ``harness.bak-*``
    directory, which ``/h2 list`` shows among backups for manual recovery.
    Concurrent swaps are kept apart by the unique staging names and by
    ``harness_mutation_lock`` at the call sites.
    """
    # The tag reaches the filesystem as part of the staging directory's name:
    # keep it to safe characters whatever the caller passed.
    safe_tag = re.sub(r"[^A-Za-z0-9_.-]", "-", tag)[:80]
    unique = uuid.uuid4().hex[:8]
    # Stage: copy src to a sibling temp directory
    stage = dest.parent / f".{dest.name}.staging-{safe_tag}-{unique}"
    old = dest.parent / f"{dest.name}.bak-{safe_tag}-{unique}"
    swapped = False
    try:
        if stage.exists():
            shutil.rmtree(stage)
        shutil.copytree(src, stage)

        # Validate staged content
        snap = HarnessSnapshot.from_dir(stage)
        errors = validate_harness_files(snap.files)
        if errors:
            shutil.rmtree(stage)
            return H2Result(ok=False, message=f"Validation failed: {'; '.join(errors)}")

        # Swap: remove old, rename stage → dest
        if dest.exists():
            dest.rename(old)
        stage.rename(dest)
        swapped = True

        # Clean up old
        if old.exists():
            shutil.rmtree(old)

        _ledger_append(vibe_home, {"op": "swap", "tag": tag, "digest": snap.digest})

        return H2Result(
            ok=True,
            message=f"Swapped harness (digest: {snap.digest})",
            data={"digest": snap.digest, "files": list(snap.files.keys())},
        )
    except Exception as exc:
        # Rollback
        if stage.exists():
            shutil.rmtree(stage)
        if old.exists() and not dest.exists():
            old.rename(dest)
        if swapped:
            # The swap itself succeeded; only the cleanup or the ledger write
            # failed. The new harness is live — say so, rather than claiming
            # a rollback that did not happen.
            return H2Result(ok=False, message=f"Swapped, but cleanup failed: {exc}")
        return H2Result(ok=False, message=f"Swap failed, rolled back: {exc}")


# ─── Ledger ──────────────────────────────────────────────────────────────

# Appends from concurrent sessions serialize on this lock.
_LEDGER_LOCK = threading.Lock()


def _ledger_append(vibe_home: Path, entry: dict[str, Any]) -> None:
    """Append an entry to the audit ledger (one writer at a time)."""
    lp = ledger_path(vibe_home)
    lp.parent.mkdir(parents=True, exist_ok=True)
    entry["ts"] = datetime.now(UTC).isoformat()
    with _LEDGER_LOCK, open(lp, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_ledger(vibe_home: Path, limit: int | None = 50) -> list[dict[str, Any]]:
    """Read recent ledger entries; ``None`` reads all of them."""
    lp = ledger_path(vibe_home)
    if not lp.exists():
        return []
    entries = []
    with open(lp, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return entries[-limit:] if limit is not None else entries


# ─── Probe Runner (Phase 2) ──────────────────────────────────────────────


@dataclass
class ProbeResult:
    """Result of running a probe with a candidate harness."""

    candidate_id: str
    verdict: str  # "pass" | "partial" | "fail" | "unavailable"
    score: float  # 0.0 - 1.0
    cost_usd: float
    duration_seconds: float
    evidence: list[str] = field(default_factory=list)
    error: str = ""
    trajectory_path: str = ""


def stage_harness_workspace(harness_files: dict[str, str], workspace: Path) -> None:
    """Write harness files into a probe workspace."""
    harness_subdir = workspace / "harness"
    harness_subdir.mkdir(parents=True, exist_ok=True)
    for relpath, content in harness_files.items():
        dest = harness_subdir / relpath
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")


# ─── Headless output parsing ────────────────────────────────────────────


def _message_text(content: Any) -> str:
    """Flatten a message's content (a list of ``{"type": "text", "text": ...}``)."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            parts.append(part["text"])
        elif isinstance(part, str):
            parts.append(part)
    return "\n".join(parts)


def parse_headless_history(output_text: str) -> list[dict[str, str]]:
    """Parse the JSON history array a headless ``--output json`` run prints.

    The real entry schema: ``message`` (``role`` + ``content`` parts),
    ``reasoning`` (a ``text`` field), ``effect`` (``detail.toolName``,
    ``detail.input``, ``state.outputText``, ``state.status``).
    """
    try:
        data = json.loads(output_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    events: list[dict[str, str]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("type")
        if kind == "message":
            text = _message_text(entry.get("content")) or str(
                entry.get("userDisplayContent") or ""
            )
            if text:
                role = "assistant" if entry.get("role") == "assistant" else "user"
                events.append({"kind": role, "text": text})
        elif kind == "reasoning":
            text = str(entry.get("text") or "")
            if text:
                events.append({"kind": "reasoning", "text": text})
        elif kind == "effect":
            detail = entry.get("detail")
            detail = detail if isinstance(detail, dict) else {}
            state = entry.get("state")
            state = state if isinstance(state, dict) else {}
            name = str(detail.get("toolName") or "?")
            args = detail.get("input")
            args = args if isinstance(args, dict) else {}
            events.append({
                "kind": "action",
                "text": f"{name}({json.dumps(args)[:4000]})",
            })
            output = state.get("outputText")
            if not isinstance(output, str) or not output:
                output = json.dumps(state["output"]) if state.get("output") else ""
            if output:
                events.append({"kind": "observation", "text": output[:50_000]})
            status = str(state.get("status") or "")
            if status and status not in {"completed", "succeeded"}:
                events.append({"kind": "error", "text": f"{name}: {status}"})
    return events


_EVENT_LABELS = {
    "user": "[USER]",
    "assistant": "[ASSISTANT]",
    "reasoning": "[REASONING]",
    "action": "[ACTION]",
    "observation": "[OBSERVATION]",
    "error": "[ERROR]",
}


def render_events(events: list[dict[str, str]], max_total: int = 100_000) -> str:
    """Render parsed events as a clipped trajectory for the judge."""
    lines: list[str] = []
    total = 0
    for event in events:
        entry = f"{_EVENT_LABELS.get(event['kind'], '[EVENT]')} {event['text']}"
        if total + len(entry) > max_total:
            lines.append("[TRUNCATED]")
            break
        lines.append(entry)
        total += len(entry)
    return "\n".join(lines)


def cost_from_export(export_path: Path) -> float:
    """Read ``cost_usd`` from a headless run's export.json (the authoritative cost)."""
    try:
        data = json.loads(export_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0.0
    cost = data.get("cost_usd", 0.0) if isinstance(data, dict) else 0.0
    try:
        return round(float(cost), 6)
    except (TypeError, ValueError):
        return 0.0


JUDGE_SYSTEM_PROMPT = """You are a strict evaluator of AI agent trajectories.

Given a task description and the agent's trajectory (actions, observations,
assistant messages), judge whether the agent successfully completed the task.

Respond with ONLY a JSON object:
{
  "verdict": "pass" | "partial" | "fail" | "unavailable",
  "score": <float 0.0-1.0>,
  "evidence": ["<verbatim quote 1>", "<verbatim quote 2>"]
}

- "pass": task fully completed, deliverable is correct
- "partial": some progress made but incomplete or flawed
- "fail": task not completed, wrong approach, or harmful output
- "unavailable": cannot judge (empty trajectory, missing information)

Evidence must be verbatim quotes from the trajectory supporting your verdict.
"""


def build_judge_prompt(task: str, trajectory: str) -> str:
    """Build the user message for the judge call."""
    return f"## Task\n{task}\n\n## Trajectory\n{trajectory}\n\n## Your Judgment (JSON only)"


def parse_judge_response(response_text: str) -> dict[str, Any]:
    """Parse the judge's JSON response. Returns dict with verdict/score/evidence."""
    # Decode the first JSON object rather than matching a greedy regex:
    # ``\{.*\}`` swallows everything between the first brace and the last,
    # including trailing prose and sibling objects.
    start = response_text.find("{")
    if start < 0:
        return {
            "verdict": "unavailable",
            "score": 0.0,
            "evidence": [],
            "notes": "No JSON found in judge response",
        }
    try:
        data, _ = json.JSONDecoder().raw_decode(response_text[start:])
        if not isinstance(data, dict):
            raise TypeError("judge response is not a JSON object")
        verdict = data.get("verdict", "unavailable")
        if verdict not in {"pass", "partial", "fail", "unavailable"}:
            verdict = "unavailable"
        score = float(data.get("score", 0.0))
        score = max(0.0, min(1.0, score))
        evidence = data.get("evidence", [])
        if not isinstance(evidence, list):
            evidence = []
        return {"verdict": verdict, "score": score, "evidence": evidence[:5]}
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        return {
            "verdict": "unavailable",
            "score": 0.0,
            "evidence": [],
            "notes": f"Parse error: {exc}",
        }


# ─── Probe Execution (Phase 2) ───────────────────────────────────────────


# Operations variables a headless run forwards besides the core ones and the
# API keys its caller allowlists: proxy, CA and locale settings a proxied or
# corporate machine needs to reach the provider.
_HEADLESS_OPS_ENV_VARS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "LANG",
    "LC_ALL",
    "TMPDIR",
)


def _headless_env(
    *,
    vibe_home: Path | None = None,
    harness_dir: Path | None = None,
    session_log_dir: Path | None = None,
    api_key_env_vars: Collection[str] = (),
) -> dict[str, str]:
    """Environment for a spawned headless vibex: core vars, the API keys the
    caller allowlists, and the proxy/CA/locale vars — nothing else.

    The API-key allowlist is explicit, built by the caller from the providers
    the config names: a substring match on the parent environment would sweep
    up unrelated secrets (AWS_SECRET_ACCESS_KEY, GITHUB_TOKEN). Probes stay
    out of the shared session store.
    """
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "VIBEX_MODE": "1",
    }
    if vibe_home:
        env["VIBE_HOME"] = str(vibe_home)
    if harness_dir:
        env["VIBE_HARNESS_DIR"] = str(harness_dir)
    if session_log_dir:
        env["VIBE_SESSION_LOG_DIR"] = str(session_log_dir)
    for key in (*api_key_env_vars, *_HEADLESS_OPS_ENV_VARS):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill the whole process tree, not just the direct child.

    The headless run spawns children of its own; signalling only the direct
    child leaves them running after the probe is gone.
    """
    if is_windows():
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def _headless_spawn_options() -> dict[str, Any]:
    if is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


async def _run_headless_process(
    cmd: list[str], *, cwd: Path, env: dict[str, str], timeout_seconds: float
) -> tuple[str, str, int | None]:
    """Direct process runner used only by the pass-through test double."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **_headless_spawn_options(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout_seconds
        )
    except TimeoutError:
        _kill_process_group(proc)
        await proc.wait()
        return "", "", None
    except BaseException:
        _kill_process_group(proc)
        try:
            await proc.wait()
        except BaseException:
            pass
        raise
    return (
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
        proc.returncode,
    )


async def _run_headless(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: float,
    sandbox: H2Sandbox,
    artifact_dir: Path | None = None,
) -> tuple[str, str, int | None]:
    """Run one headless command inside the prepared boundary."""
    return await sandbox.run(
        cmd,
        cwd=cwd,
        env=env,
        timeout_seconds=timeout_seconds,
        artifact_dir=artifact_dir,
    )


async def run_probe(  # noqa: PLR0913 - the run context plus per-call knobs
    vibe_home: Path,
    candidate_files: dict[str, str],
    task: str,
    candidate_id: str,
    run_dir: Path,
    *,
    sandbox: H2Sandbox,
    thinking: str = "",
    max_price_usd: float = 0.50,
    time_limit_seconds: float = 120.0,
    vibe_bin: str = "vibex",
    api_key_env_vars: Collection[str] = (),
) -> ProbeResult:
    """Run a single probe: stage harness, spawn headless vibe, collect trajectory.

    The probe is a headless ``vibex`` run in a temp workspace with the
    candidate harness mounted via ``VIBE_HARNESS_DIR``. Cost comes
    from the run's ``export.json``. Artifacts and sessions stay under
    ``run_dir/artifacts/<candidate_id>``, outside the candidate snapshot, so
    winner selection and adopt see only harness files.
    """
    start = time.monotonic()
    ws = Path(tempfile.mkdtemp(prefix=f"h2-probe-{candidate_id}-"))
    artifact_dir = run_dir / "artifacts" / candidate_id
    export_dir = artifact_dir / "export"
    raw_path = artifact_dir / "output.json"
    trajectory_path = artifact_dir / "trajectory.txt"

    try:
        # Stage the candidate harness
        stage_harness_workspace(candidate_files, ws)
        artifact_dir.mkdir(parents=True, exist_ok=True)

        # Build environment: point vibe at the candidate harness, and keep
        # the probe's sessions beside its artifacts, not in the shared store.
        env = _headless_env(
            vibe_home=vibe_home,
            harness_dir=ws / "harness",
            session_log_dir=artifact_dir / "sessions",
            api_key_env_vars=api_key_env_vars,
        )

        # Spawn headless vibe. A prompt file avoids per-argument size caps.
        task_path = ws / "task.md"
        task_path.write_text(task, encoding="utf-8")
        cmd = [
            vibe_bin,
            "--prompt-file",
            str(task_path),
            "--output",
            "json",
            "--output-dir",
            str(export_dir),
            "--max-price",
            str(max_price_usd),
            "--time-limit",
            str(time_limit_seconds),
        ]
        if thinking:
            cmd += ["--thinking", thinking]

        stdout, stderr_text, returncode = await _run_headless(
            cmd,
            cwd=ws,
            env=env,
            timeout_seconds=time_limit_seconds + 30,
            sandbox=sandbox,
            artifact_dir=artifact_dir,
        )
        if returncode is None:
            return ProbeResult(
                candidate_id=candidate_id,
                verdict="unavailable",
                score=0.0,
                cost_usd=0.0,
                duration_seconds=time.monotonic() - start,
                error=f"Probe timed out after {time_limit_seconds}s",
            )

        duration = time.monotonic() - start

        # Keep the raw history next to the artifacts, and the rendered
        # trajectory the judge reads.
        raw_path.write_text(stdout, encoding="utf-8")
        events = parse_headless_history(stdout)
        trajectory_path.write_text(render_events(events), encoding="utf-8")

        return ProbeResult(
            candidate_id=candidate_id,
            verdict="unavailable",  # Judge hasn't scored yet
            score=0.0,
            cost_usd=cost_from_export(export_dir / "export.json"),
            duration_seconds=duration,
            trajectory_path=str(trajectory_path),
            error=""
            if returncode == 0
            else f"Exit code {returncode}: {stderr_text[:500]}",
        )

    except Exception as exc:
        return ProbeResult(
            candidate_id=candidate_id,
            verdict="unavailable",
            score=0.0,
            cost_usd=0.0,
            duration_seconds=time.monotonic() - start,
            error=str(exc),
        )
    finally:
        shutil.rmtree(ws, ignore_errors=True)


# ─── Headless LLM Calls (proposer + judge) ───────────────────────────────


async def call_headless_llm(
    prompt: str,
    *,
    sandbox: H2Sandbox,
    system_prompt: str = "",
    thinking: str = "",
    max_price_usd: float = 0.25,
    time_limit_seconds: float = 60.0,
    vibe_bin: str = "vibex",
    vibe_home: Path | None = None,
    api_key_env_vars: Collection[str] = (),
) -> str:
    """Make a one-shot LLM call via headless vibex.

    Returns the raw text output. Used for proposer and judge calls.
    """
    ws = Path(tempfile.mkdtemp(prefix="h2-llm-"))
    try:
        # The call's sessions stay inside its own workspace, out of the
        # shared session store.
        env = _headless_env(
            vibe_home=vibe_home,
            session_log_dir=ws / "sessions",
            api_key_env_vars=api_key_env_vars,
        )

        # Build the full prompt. A file avoids per-argument size caps.
        full_prompt = prompt
        if system_prompt:
            full_prompt = f"{system_prompt}\n\n{prompt}"
        prompt_path = ws / "prompt.md"
        prompt_path.write_text(full_prompt, encoding="utf-8")

        cmd = [
            vibe_bin,
            "--prompt-file",
            str(prompt_path),
            "--output",
            "text",
            "--max-price",
            str(max_price_usd),
            "--time-limit",
            str(time_limit_seconds),
            "--max-turns",
            "1",
        ]
        if thinking:
            cmd += ["--thinking", thinking]

        stdout, _, _ = await _run_headless(
            cmd,
            cwd=ws,
            env=env,
            timeout_seconds=time_limit_seconds + 15,
            sandbox=sandbox,
        )
        return stdout

    except Exception:
        return ""
    finally:
        shutil.rmtree(ws, ignore_errors=True)


PROPOSER_SYSTEM_PROMPT = """You are a harness optimizer. You propose improvements to AI agent harness files.

Return ONLY a JSON array of candidate edit sets. Each edit set maps file paths
to their full new content. Use "" (empty string) to delete a file.

Editable files: systemprompt.md, tool_guidance.md, skills/<name>/SKILL.md
NEVER edit: guardrails.md (frozen)

Example output:
[
  {"systemprompt.md": "You are an expert coding assistant..."},
  {"systemprompt.md": "Alternative prompt...", "tool_guidance.md": "Use tools wisely..."}
]"""


def build_proposer_prompt(
    current_files: dict[str, str], task: str, max_candidates: int = 3
) -> str:
    """Build the user message for the proposer call."""
    # Whole-file replacement proposals need the whole file in view: a
    # truncated file invites the proposer to rewrite a tail it never saw.
    files_text = "\n".join(
        f"--- {path} ---\n{content[:MAX_FILE_SIZE]}"
        for path, content in current_files.items()
    )
    return f"""## Current Harness Files
{files_text}

## Task the Agent Needs to Complete
{task}

## Your Job
Propose {max_candidates} alternative harness configurations that would help an
agent complete this task better. Return a JSON array of edit sets."""


def _valid_edits(item: Any) -> dict[str, str]:
    """Keep only string-to-string entries whose paths a proposal may edit."""
    if not isinstance(item, dict):
        return {}
    edits: dict[str, str] = {}
    for k, v in item.items():
        if (
            isinstance(k, str)
            and isinstance(v, str)
            and validate_proposal_path(k) is None
        ):
            edits[k] = v
    return edits


def parse_proposer_response(response_text: str) -> list[dict[str, str]]:
    """Parse the proposer's JSON array response."""
    # Decode the first JSON array rather than matching a greedy regex (see
    # parse_judge_response).
    start = response_text.find("[")
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(response_text[start:])
        if not isinstance(data, list):
            return []
        result = []
        for item in data:
            edits = _valid_edits(item)
            if edits:
                result.append(edits)
        return result
    except (json.JSONDecodeError, TypeError):
        return []
