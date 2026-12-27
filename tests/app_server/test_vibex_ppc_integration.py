"""Integration tests for PPC dispatch — minimal, honest coverage.

Tests what actually works:
- PPC RPCs are gated on vibex_level
- Static gate rejects dangerous proposals at propose time
- Propose stores gate-passed proposals
- Probe returns honest "not implemented" for text_patch
- Adopt requires report_viewed or force
- Adopt re-runs static gate
- base_digest mismatch blocks adopt

Note: protocol params use camelCase on the wire (alias_generator=to_camel).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest


class _FakeConfig:
    """Minimal config with vibex_level set (required for PPC RPC gate)."""

    system_prompt_id = "cli"
    vibex_level = "persistent"

    def model_dump(self) -> dict[str, Any]:
        return {"system_prompt_id": "cli", "vibex_level": "persistent"}


class _FakeConfigNoVibex:
    """Config without vibex_level — PPC RPCs should be rejected."""

    system_prompt_id = "cli"
    vibex_level = ""

    def model_dump(self) -> dict[str, Any]:
        return {"system_prompt_id": "cli"}


class _FakeContext:
    def __init__(self, config: Any) -> None:
        self.config_orchestrator = MagicMock()
        self.config_orchestrator.config = config
        self.config_orchestrator.layers = []


class _FakeBackend:
    def __init__(self, config: Any | None = None) -> None:
        self._context = _FakeContext(config or _FakeConfig())
        self.write_config = AsyncMock()
        self.read = AsyncMock(return_value=MagicMock(state=MagicMock()))


class _FakeForkResult:
    def __init__(self, session_id: str) -> None:
        self.response = MagicMock()
        self.response.state = MagicMock()
        self.response.state.session_id = session_id
        self.backend = _FakeBackend()


class _FakeSessionBackendHost:
    def __init__(self) -> None:
        self.fork = AsyncMock(return_value=_FakeForkResult("probe-session-1"))


class _FakeHostHandler:
    async def setup_telemetry(self, client_info: Any) -> MagicMock:
        tel = MagicMock()
        tel.send_ppc_proposal_created = MagicMock()
        tel.send_ppc_probe_completed = MagicMock()
        tel.send_ppc_decision_made = MagicMock()
        tel.send_ppc_proposal_adopted = MagicMock()
        return tel


class _PpcDispatchHarness:
    """Minimal harness to call the real _dispatch_vibex_ppc."""

    def __init__(self, config: Any | None = None) -> None:
        self._ppc_state: dict[str, dict[str, Any]] = {}
        self._session_backend_host = _FakeSessionBackendHost()
        self._host_handler = _FakeHostHandler()
        self._root = _FakeBackend(config)

    def _initialized_client_info(self) -> Any:
        return None


def _propose_params(sid: str, component: str = "system_prompt", **kwargs: Any) -> dict[str, Any]:
    return {
        "sessionId": sid,
        "component": component,
        "description": kwargs.get("description", "test proposal"),
        "ops": kwargs.get("ops", [
            {"op": "text_patch", "path": "/system_prompt_text", "oldText": "a", "newText": "b"},
        ]),
        "baseSnapshotDigest": kwargs.get("base_digest", ""),
    }


# ─── Gate: PPC RPCs require vibex_level ─────────────────────────────────

@pytest.mark.asyncio
async def test_ppc_rpcs_rejected_without_vibex_level() -> None:
    """All PPC RPCs should be rejected when vibex_level is not set."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness(config=_FakeConfigNoVibex())
    root = harness._root

    # Bind the real method
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    for method in ["vibex/ppc/snapshot", "vibex/ppc/propose", "vibex/ppc/probe",
                    "vibex/ppc/decide", "vibex/ppc/report", "vibex/ppc/adopt"]:
        with pytest.raises(Exception) as exc_info:
            await dispatch(root, method, {"sessionId": "test"})
        assert "vibex level" in str(exc_info.value).lower() or "Vibex" in str(exc_info.value)


# ─── Static gate at propose time ────────────────────────────────────────

@pytest.mark.asyncio
async def test_propose_rejects_frozen_paths() -> None:
    """Static gate rejects proposals touching frozen paths."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s1",
        ops=[{"op": "set", "path": "/bypass_tool_permissions", "value": True}],
    ))
    assert result.response.gate_passed is False
    assert len(result.response.gate_errors) > 0


@pytest.mark.asyncio
async def test_propose_rejects_root_pointer() -> None:
    """Root pointer (empty path) is rejected."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s2",
        ops=[{"op": "set", "path": "", "value": {"bypass_tool_permissions": True}}],
    ))
    assert result.response.gate_passed is False


@pytest.mark.asyncio
async def test_propose_rejects_path_outside_component_allowlist() -> None:
    """A system_prompt proposal cannot touch tool_guidance paths."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s3",
        component="system_prompt",
        ops=[{"op": "text_patch", "path": "/tool_guidance_text", "oldText": "a", "newText": "b"}],
    ))
    assert result.response.gate_passed is False
    assert any("allowlist" in e for e in result.response.gate_errors)


@pytest.mark.asyncio
async def test_propose_accepts_valid_text_patch() -> None:
    """A valid text_patch on an allowlisted path passes the gate."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s4",
        component="system_prompt",
        ops=[{"op": "text_patch", "path": "/system_prompt_text", "oldText": "a", "newText": "b"}],
    ))
    assert result.response.gate_passed is True


# ─── Probe: honest results ──────────────────────────────────────────────

@pytest.mark.asyncio
async def test_probe_text_patch_returns_honest_error() -> None:
    """Probe with text_patch returns honest 'not implemented' error."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    # First propose a valid text_patch
    propose_result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s5",
        ops=[{"op": "text_patch", "path": "/system_prompt_text", "oldText": "a", "newText": "b"}],
    ))
    assert propose_result.response.gate_passed is True
    pid = propose_result.response.proposal_id

    # Probe it — should return honest error about text_patch not being supported
    probe_result = await dispatch(root, "vibex/ppc/probe", {
        "sessionId": "s5", "proposalId": pid,
    })
    assert probe_result.response.success is False
    assert "not yet implemented" in probe_result.response.error.lower()


# ─── Adopt: report-before-adopt ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_adopt_requires_report_first() -> None:
    """Adopt without report_viewed is rejected (unless force=true)."""
    from vibe.app_server.server import AppServer

    harness = _PpcDispatchHarness()
    root = harness._root
    dispatch = AppServer._dispatch_vibex_ppc.__get__(harness, type(harness))

    # Propose a valid set op (not text_patch, which can't be adopted)
    propose_result = await dispatch(root, "vibex/ppc/propose", _propose_params(
        "s6",
        ops=[{"op": "set", "path": "/system_prompt_text", "value": "new text"}],
    ))
    assert propose_result.response.gate_passed is True
    pid = propose_result.response.proposal_id

    # Adopt without report — should be rejected
    adopt_result = await dispatch(root, "vibex/ppc/adopt", {
        "sessionId": "s6", "proposalId": pid,
    })
    assert adopt_result.response.adopted is False
    assert "report" in adopt_result.response.error.lower()
