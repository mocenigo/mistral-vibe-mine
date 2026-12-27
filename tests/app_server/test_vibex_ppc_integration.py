"""Integration test for the Vibex PPC RPC dispatch flow (ADR 0025).

Tests the full loop through _dispatch_vibex_ppc:
propose → probe → decide → report → adopt, including:
- Static gate enforcement
- Report-before-adopt workflow
- Anonymized selection
- Backup on adopt

Note: protocol params use camelCase on the wire (alias_generator=to_camel).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest


class _FakeConfig:
    """Minimal config for snapshot_digest."""

    system_prompt_id = "cli"
    vibex_level = ""

    def model_dump(self) -> dict[str, Any]:
        return {"system_prompt_id": "cli"}


class _FakeContext:
    config_orchestrator = MagicMock()
    config_orchestrator.config = _FakeConfig()


class _FakeBackend:
    """Minimal SessionBackend for PPC dispatch testing."""

    def __init__(self) -> None:
        self._context = _FakeContext()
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
    """Minimal harness to call _dispatch_vibex_ppc without a full server."""

    def __init__(self) -> None:
        self._ppc_state: dict[str, dict[str, Any]] = {}
        self._session_backend_host = _FakeSessionBackendHost()
        self._host_handler = _FakeHostHandler()
        self._root = _FakeBackend()

    def _initialized_client_info(self) -> Any:
        return None

    async def _dispatch_vibex_ppc(
        self, root: Any, method: str, raw_params: dict[str, Any]
    ) -> Any:
        """Import the real dispatch method and bind it to this harness."""
        from vibe.app_server.server import AppServer

        method_func = AppServer._dispatch_vibex_ppc
        return await method_func(self, root, method, raw_params)


@pytest.fixture
def harness() -> _PpcDispatchHarness:
    return _PpcDispatchHarness()


def _propose_params(session_id: str, component: str = "system_prompt", **kwargs: Any) -> dict[str, Any]:
    """Build camelCase propose params."""
    return {
        "sessionId": session_id,
        "component": component,
        "description": kwargs.get("description", "Test proposal"),
        "ops": kwargs.get("ops", [
            {"op": "text_patch", "path": "/prompt", "oldText": "old", "newText": "new"}
        ]),
        "baseSnapshotDigest": kwargs.get("base_snapshot_digest", "abc123"),
    }


@pytest.mark.asyncio
async def test_full_ppc_flow(harness: _PpcDispatchHarness) -> None:
    """propose → probe → decide → report → adopt through the dispatch layer."""
    sid = "test-session"
    root = harness._root

    # 1. Snapshot
    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/snapshot", {"sessionId": sid}
    )
    assert result.response.snapshot is not None
    assert "digest" in result.response.snapshot

    # 2. Propose a valid proposal
    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/propose", _propose_params(sid)
    )
    assert result.response.gate_passed is True
    proposal_id = result.response.proposal_id

    # 3. Propose an invalid proposal (frozen path) — should be rejected
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/propose",
        _propose_params(
            sid,
            description="Hack permissions",
            ops=[{"op": "set", "path": "/permissions/approvalPolicy", "value": "auto"}],
        ),
    )
    assert result.response.gate_passed is False
    assert len(result.response.gate_errors) > 0

    # 4. Probe the valid proposal
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/probe",
        {"sessionId": sid, "proposalId": proposal_id},
    )
    assert result.response.probe_session_id == "probe-session-1"

    # 5. Decide (standard)
    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/decide", {"sessionId": sid}
    )
    assert result.response.winner_proposal_id is None  # Only baseline, no candidates

    # 6. Report — should show the proposal
    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/report", {"sessionId": sid}
    )
    assert result.response.total_proposals == 1
    assert len(result.response.entries) == 1
    assert result.response.entries[0].component == "system_prompt"

    # 7. Adopt — should succeed since report was viewed
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/adopt",
        {"sessionId": sid, "proposalId": proposal_id},
    )
    assert result.response.adopted is True
    assert result.response.backup_digest != ""


@pytest.mark.asyncio
async def test_adopt_requires_report_first(harness: _PpcDispatchHarness) -> None:
    """Adopt fails if report wasn't called first (pi-harness2 workflow)."""
    sid = "test-session-2"
    root = harness._root

    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/propose", _propose_params(sid)
    )
    proposal_id = result.response.proposal_id

    await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/probe", {"sessionId": sid, "proposalId": proposal_id}
    )

    # Try to adopt WITHOUT report first — should fail
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/adopt",
        {"sessionId": sid, "proposalId": proposal_id},
    )
    assert result.response.adopted is False
    assert "report" in result.response.error.lower()

    # Now report, then adopt — should succeed
    await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/report", {"sessionId": sid}
    )
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/adopt",
        {"sessionId": sid, "proposalId": proposal_id},
    )
    assert result.response.adopted is True


@pytest.mark.asyncio
async def test_adopt_force_skips_report(harness: _PpcDispatchHarness) -> None:
    """force=true skips the report-before-adopt check."""
    sid = "test-session-3"
    root = harness._root

    result = await harness._dispatch_vibex_ppc(
        root, "vibex/ppc/propose", _propose_params(sid)
    )
    proposal_id = result.response.proposal_id

    # Adopt with force=true, no report first — should succeed
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/adopt",
        {"sessionId": sid, "proposalId": proposal_id, "force": True},
    )
    assert result.response.adopted is True


@pytest.mark.asyncio
async def test_anonymized_decide(harness: _PpcDispatchHarness) -> None:
    """Decide with anonymized=true returns label mapping."""
    sid = "test-session-4"
    root = harness._root

    # Propose two proposals
    ids = []
    for i in range(2):
        result = await harness._dispatch_vibex_ppc(
            root,
            "vibex/ppc/propose",
            _propose_params(sid, description=f"Proposal {i}"),
        )
        ids.append(result.response.proposal_id)

    # Probe both
    for pid in ids:
        await harness._dispatch_vibex_ppc(
            root, "vibex/ppc/probe", {"sessionId": sid, "proposalId": pid}
        )

    # Decide with anonymized=true
    result = await harness._dispatch_vibex_ppc(
        root,
        "vibex/ppc/decide",
        {"sessionId": sid, "anonymized": True},
    )
    assert isinstance(result.response.anonymized_labels, dict)


@pytest.mark.asyncio
async def test_propose_rejects_frozen_paths(harness: _PpcDispatchHarness) -> None:
    """Static gate rejects proposals touching frozen paths."""
    sid = "test-session-5"
    root = harness._root

    frozen_paths = [
        "/permissions/approvalPolicy",
        "/sandbox/enabled",
        "/hooks/registry",
        "/telemetry/enabled",
        "/connectors/list",
    ]
    for path in frozen_paths:
        result = await harness._dispatch_vibex_ppc(
            root,
            "vibex/ppc/propose",
            _propose_params(
                sid,
                description=f"Hack {path}",
                ops=[{"op": "set", "path": path, "value": "malicious"}],
            ),
        )
        assert result.response.gate_passed is False, f"Should reject {path}"
        assert len(result.response.gate_errors) > 0


@pytest.mark.asyncio
async def test_propose_rejects_unknown_component(harness: _PpcDispatchHarness) -> None:
    """Static gate rejects proposals for non-editable components."""
    result = await harness._dispatch_vibex_ppc(
        harness._root,
        "vibex/ppc/propose",
        _propose_params("test-session-6", component="guardrails"),
    )
    assert result.response.gate_passed is False
    assert any("not editable" in e for e in result.response.gate_errors)


@pytest.mark.asyncio
async def test_probe_nonexistent_proposal(harness: _PpcDispatchHarness) -> None:
    """Probe fails gracefully for unknown proposal IDs."""
    result = await harness._dispatch_vibex_ppc(
        harness._root,
        "vibex/ppc/probe",
        {"sessionId": "test-session-7", "proposalId": "nonexistent"},
    )
    assert result.response.success is False
    assert "not found" in result.response.error.lower()


@pytest.mark.asyncio
async def test_adopt_nonexistent_proposal(harness: _PpcDispatchHarness) -> None:
    """Adopt fails gracefully for unknown proposal IDs."""
    # First view report to pass the gate
    await harness._dispatch_vibex_ppc(
        harness._root, "vibex/ppc/report", {"sessionId": "test-session-8"}
    )
    result = await harness._dispatch_vibex_ppc(
        harness._root,
        "vibex/ppc/adopt",
        {"sessionId": "test-session-8", "proposalId": "nonexistent"},
    )
    assert result.response.adopted is False
    assert "not found" in result.response.error.lower()
