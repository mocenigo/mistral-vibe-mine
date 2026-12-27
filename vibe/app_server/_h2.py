"""File-based harness management for Vibex PPC loop (ADR 0026).

The harness is a directory of files at ~/.vibe/harness/. This module provides
pure filesystem operations: init, save, load, reset, list, status.

Design principles (from pi-harness2):
- Whole-file replacement, not diff patches
- Every mutate operation backs up first
- Factory defaults are read-only
- Atomic swaps with rollback on failure
- Everything on disk, no in-memory state
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    """Timestamped backup directory."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return vibe_home / f"harness.bak-{tag}-{ts}"


# ─── Harness file surface (deny-by-default allowlist) ────────────────────

# Files that make up the harness. Only these can be read/written.
HARNESS_SURFACE: frozenset[str] = frozenset({
    "systemprompt.md",
    "tool_guidance.md",
    "guardrails.md",       # FROZEN — readable but never writable via PPC
    "skills",
    "sub_agents",
})

# Files that are structurally frozen — never editable by the PPC loop.
FROZEN_FILES: frozenset[str] = frozenset({
    "guardrails.md",
})

# Maximum size per file (bytes).
MAX_FILE_SIZE = 24_000

# Maximum total harness size (bytes).
MAX_TOTAL_SIZE = 100_000


# ─── Data types ──────────────────────────────────────────────────────────

@dataclass
class HarnessFile:
    """One file in the harness tree."""
    path: str          # relative path within harness/
    content: str
    size: int


@dataclass
class HarnessSnapshot:
    """A complete snapshot of the harness directory."""
    files: dict[str, str]     # relpath → content
    digest: str               # SHA-256 of sorted (path, content) pairs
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
    """Validate a harness-relative path. Returns error message or None."""
    if not relpath or relpath.startswith("/") or ".." in relpath:
        return f"Invalid path: {relpath!r}"
    top = relpath.split("/")[0]
    if top not in HARNESS_SURFACE:
        return f"Path {relpath!r} not in harness surface"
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
    - ~/.vibe/harness/ with initial files
    - ~/.vibe/saves/_factory/ with read-only defaults
    - ~/.vibe/ppc/ directory structure
    """
    hd = harness_dir(vibe_home)
    fd = factory_dir(vibe_home)

    if hd.exists() and any(hd.iterdir()):
        return H2Result(ok=False, message="Harness already initialized. Use /h2:reset to restore factory defaults.")

    # Create directory structure
    hd.mkdir(parents=True, exist_ok=True)
    fd.mkdir(parents=True, exist_ok=True)
    runs_dir(vibe_home).mkdir(parents=True, exist_ok=True)
    library_dir(vibe_home).mkdir(parents=True, exist_ok=True)

    # Write initial files to both live and factory
    for relpath, content in source_prompts.items():
        err = validate_harness_path(relpath)
        if err:
            continue  # Skip invalid paths during init
        for base in (hd, fd):
            dest = base / relpath
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

    _ledger_append(vibe_home, {"op": "init", "files": list(source_prompts.keys())})

    snap = HarnessSnapshot.from_dir(hd)
    return H2Result(
        ok=True,
        message=f"Initialized harness with {len(snap.files)} files (digest: {snap.digest})",
        data={"digest": snap.digest, "files": list(snap.files.keys())},
    )


def h2_status(vibe_home: Path) -> H2Result:
    """Show current harness status."""
    hd = harness_dir(vibe_home)
    if not hd.exists():
        return H2Result(ok=False, message="Harness not initialized. Run /h2:init first.")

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


def h2_load(vibe_home: Path, name: str) -> H2Result:
    """Load a named save into the live harness. Backs up current first."""
    src = saves_dir(vibe_home) / name
    if not src.is_dir():
        return H2Result(ok=False, message=f"Save {name!r} not found.")

    hd = harness_dir(vibe_home)

    # Backup current live harness
    backup = backup_dir(vibe_home, "manual")
    if hd.exists():
        shutil.copytree(hd, backup)

    # Atomic swap: stage → rename
    return _atomic_swap(vibe_home, src, hd, f"load:{name}")


def h2_reset(vibe_home: Path, backup_id: str | None = None) -> H2Result:
    """Reset harness to factory defaults or a specific backup."""
    hd = harness_dir(vibe_home)

    if backup_id:
        src = vibe_home / f"harness.bak-{backup_id}"
        if not src.is_dir():
            # Try matching by suffix
            matches = [d for d in vibe_home.iterdir()
                      if d.is_dir() and d.name.startswith(f"harness.bak-{backup_id}")]
            if not matches:
                return H2Result(ok=False, message=f"Backup {backup_id!r} not found.")
            src = matches[0]
    else:
        src = factory_dir(vibe_home)
        if not src.is_dir():
            return H2Result(ok=False, message="Factory defaults not found. Run /h2:init first.")

    # Backup current before reset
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
                saves.append({"name": d.name, "digest": snap.digest, "files": len(snap.files)})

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
    """Atomically replace dest with src contents. Rollback on failure."""
    # Stage: copy src to a sibling temp directory
    stage = dest.parent / f".{dest.name}.staging-{tag}"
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
        old = dest.parent / f".{dest.name}.old-{tag}"
        if dest.exists():
            dest.rename(old)
        stage.rename(dest)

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
        old = dest.parent / f".{dest.name}.old-{tag}"
        if old.exists() and not dest.exists():
            old.rename(dest)
        return H2Result(ok=False, message=f"Swap failed, rolled back: {exc}")


# ─── Ledger ──────────────────────────────────────────────────────────────

def _ledger_append(vibe_home: Path, entry: dict[str, Any]) -> None:
    """Append an entry to the audit ledger."""
    lp = ledger_path(vibe_home)
    lp.parent.mkdir(parents=True, exist_ok=True)
    entry["ts"] = datetime.now(timezone.utc).isoformat()
    with open(lp, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_ledger(vibe_home: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Read recent ledger entries."""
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
    return entries[-limit:]
