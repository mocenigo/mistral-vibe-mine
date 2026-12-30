from __future__ import annotations

import asyncio
from threading import RLock
from types import SimpleNamespace
from typing import Any, cast

import pytest

from mistralai_vibe_local_harness.protocol import (
    RustProvidedToolCall,
    RustProvidedToolCallAction,
    RustProvidedToolDefinition,
    RustToolGroupDefinition,
    RustToolSucceededEvent,
)
from mistralai_vibe_local_harness.session_api.app_server.session.models import (
    CallbackResult,
    TextContentBlock,
)
from mistralai_vibe_local_harness.vibe._declared_tools import (
    CLIENT_TOOL_CALLBACK_OPENED,
    CLIENT_TOOL_CALLBACK_RESOLVED,
    DETACHED_CALLBACK_KIND,
    DETACHED_MODE,
    DETACHED_MODE_KEY,
    SessionClientTools,
    client_tool_callback_id,
)
from mistralai_vibe_local_harness.vibe._storage import (
    RuntimeCallbackV1,
    UnifiedSessionStore,
)


def _groups(*, detached: bool) -> tuple[RustToolGroupDefinition, ...]:
    schema: dict[str, Any] = {"type": "object"}
    if detached:
        schema[DETACHED_MODE_KEY] = DETACHED_MODE
    return (
        RustToolGroupDefinition(
            name="ui",
            tools=[
                RustProvidedToolDefinition(
                    name="ask_user_question_async",
                    output_schema=schema,
                    exposure="direct",
                )
            ],
        ),
    )


def _action() -> RustProvidedToolCallAction:
    return RustProvidedToolCallAction(
        action_id="question-action",
        turn_id="turn-1",
        call_id="question-call",
        call=RustProvidedToolCall(
            group_name="ui",
            tool_name="ask_user_question_async",
            arguments={
                "questions": [
                    {
                        "question": "Ship it?",
                        "options": [{"label": "Yes"}, {"label": "No"}],
                    }
                ]
            },
        ),
    )


def _answer(callback_id: str, answer: str = "Yes") -> CallbackResult:
    output = {
        "answers": [{"question": "Ship it?", "answer": answer, "isOther": False}],
        "cancelled": False,
    }
    return CallbackResult(
        callback_id=callback_id, output=output, content=[TextContentBlock(text="Yes")]
    )


class _Durable:
    def __init__(self) -> None:
        self.callbacks: dict[str, RuntimeCallbackV1] = {}
        self.register_calls = 0

    async def register(self, callback_id: str, callback: dict[str, Any]) -> None:
        self.register_calls += 1
        self.callbacks[callback_id] = RuntimeCallbackV1(
            callback_id=callback_id,
            kind=DETACHED_CALLBACK_KIND,
            state="pending",
            routing=callback,
        )

    async def resolve(self, callback_id: str, result: Any, failed: bool) -> bool:
        stored = self.callbacks.get(callback_id)
        if stored is None:
            return False
        if stored.state != "pending":
            return stored.result == result
        self.callbacks[callback_id] = stored.model_copy(
            update={"state": "failed" if failed else "resolved", "result": result}
        )
        return True


def _tools(
    durable: _Durable, events: list[dict[str, Any]], *, detached: bool = True
) -> SessionClientTools:
    return SessionClientTools(
        "session-1",
        groups=_groups(detached=detached),
        sink=events.append,
        detached_register=durable.register,
        detached_resolve=durable.resolve,
    )


@pytest.mark.asyncio
async def test_detached_call_returns_pending_and_keeps_callback_open() -> None:
    durable = _Durable()
    events: list[dict[str, Any]] = []
    tools = _tools(durable, events)

    event = await tools.call(_action())

    assert isinstance(event, RustToolSucceededEvent)
    callback_id = client_tool_callback_id("question-action")
    assert event.result.structured_content == {
        "accepted": True,
        "callbackId": callback_id,
        "pending": True,
    }
    [callback] = tools.open_callbacks()
    assert callback["id"] == callback_id
    assert callback["detached"] is True
    assert durable.callbacks[callback_id].state == "pending"
    assert events == [{"type": CLIENT_TOOL_CALLBACK_OPENED, "callback": callback}]
    assert not tools.answer(_answer(callback_id))
    assert tools.open_callbacks() == [callback]


@pytest.mark.asyncio
async def test_detached_answer_resolves_durably_and_retry_is_idempotent() -> None:
    durable = _Durable()
    events: list[dict[str, Any]] = []
    tools = _tools(durable, events)
    await tools.call(_action())
    callback_id = client_tool_callback_id("question-action")
    answer = _answer(callback_id)

    assert await tools.answer_async(answer)
    assert tools.open_callbacks() == []
    assert durable.callbacks[callback_id].state == "resolved"
    assert events[-1] == {
        "type": CLIENT_TOOL_CALLBACK_RESOLVED,
        "callbackId": callback_id,
        "turnId": "turn-1",
        "outcome": {"outcome": "answered", "output": answer.output},
    }

    assert await tools.answer_async(answer)
    assert len(events) == 2

    assert not await tools.answer_async(_answer(callback_id, "No"))
    assert durable.callbacks[callback_id].result == answer.model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    assert len(events) == 2


@pytest.mark.asyncio
async def test_detached_callback_restores_under_the_same_id() -> None:
    durable = _Durable()
    events: list[dict[str, Any]] = []
    tools = _tools(durable, events)
    await tools.call(_action())
    callback_id = client_tool_callback_id("question-action")
    stored = durable.callbacks[callback_id]
    restored_events: list[dict[str, Any]] = []
    restored = SessionClientTools(
        "session-1",
        groups=_groups(detached=True),
        sink=restored_events.append,
        detached_resolve=durable.resolve,
    )

    opened = restored.restore_detached([stored])

    assert opened == [
        {"type": CLIENT_TOOL_CALLBACK_OPENED, "callback": tools.open_callbacks()[0]}
    ]
    assert restored.open_callbacks() == tools.open_callbacks()
    assert await restored.answer_async(_answer(callback_id))
    assert restored.open_callbacks() == []


@pytest.mark.asyncio
async def test_detached_recall_after_restore_reuses_the_registration() -> None:
    durable = _Durable()
    tools = _tools(durable, [])
    await tools.call(_action())
    callback_id = client_tool_callback_id("question-action")
    stored = durable.callbacks[callback_id]
    restored_events: list[dict[str, Any]] = []
    restored = SessionClientTools(
        "session-1",
        groups=_groups(detached=True),
        sink=restored_events.append,
        detached_register=durable.register,
        detached_resolve=durable.resolve,
    )
    restored.restore_detached([stored])
    restored_events.clear()

    event = await restored.call(_action())

    assert isinstance(event, RustToolSucceededEvent)
    assert event.result.structured_content == {
        "accepted": True,
        "callbackId": callback_id,
        "pending": True,
    }
    assert durable.register_calls == 1
    assert restored_events == []


@pytest.mark.asyncio
async def test_detached_registration_precedes_in_memory_visibility() -> None:
    durable = _Durable()
    tools = _tools(durable, [])
    visible_during_register: list[list[dict[str, Any]]] = []
    register = durable.register

    async def observe(callback_id: str, callback: dict[str, Any]) -> None:
        visible_during_register.append(tools.open_callbacks())
        await register(callback_id, callback)

    tools.detached_register = observe
    await tools.call(_action())

    assert visible_during_register == [[]]


def test_storage_deduplicates_registration_before_append() -> None:
    routing: dict[str, Any] = {"id": "callback-1", "kind": "client_tool"}
    conflicting: dict[str, Any] = {"id": "other"}
    stored = RuntimeCallbackV1(
        callback_id="callback-1",
        kind=DETACHED_CALLBACK_KIND,
        state="pending",
        routing=routing,
    )

    class Store:
        def __init__(self) -> None:
            self._publication_lock = RLock()
            self._journal_capacity_lock = RLock()

        def load(self) -> SimpleNamespace:
            return SimpleNamespace(runtime_state=SimpleNamespace(callbacks=[stored]))

        def append_record(self, *args: Any) -> None:
            raise AssertionError("a duplicate registration reached the journal")

    store = Store()
    register = UnifiedSessionStore.register_callback

    assert (
        register(cast(Any, store), "callback-1", DETACHED_CALLBACK_KIND, routing)
        is None
    )
    with pytest.raises(ValueError, match="conflicting callback identity"):
        register(cast(Any, store), "callback-1", DETACHED_CALLBACK_KIND, conflicting)


@pytest.mark.asyncio
async def test_detached_call_without_durable_registration_fails_closed() -> None:
    events: list[dict[str, Any]] = []
    tools = SessionClientTools(
        "session-1", groups=_groups(detached=True), sink=events.append
    )

    event = await tools.call(_action())

    assert not isinstance(event, RustToolSucceededEvent)
    assert tools.open_callbacks() == []
    assert events == []


@pytest.mark.asyncio
async def test_blocking_call_still_waits_for_its_answer() -> None:
    durable = _Durable()
    events: list[dict[str, Any]] = []
    tools = _tools(durable, events, detached=False)
    call = asyncio.create_task(tools.call(_action()))
    await asyncio.sleep(0)

    assert not call.done()
    [callback] = tools.open_callbacks()
    assert "detached" not in callback
    answer_id = callback["id"]
    assert isinstance(answer_id, str)

    assert await tools.answer_async(_answer(answer_id))
    event = await call
    assert isinstance(event, RustToolSucceededEvent)
    assert event.result.structured_content == _answer(answer_id).output
    assert tools.open_callbacks() == []
