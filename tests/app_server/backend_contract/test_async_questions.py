from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
import json
from typing import Any

import httpx
import pytest
import respx

from tests.app_server.backend_contract.conftest import read_session
from vibe.app_server._process_services import ProcessServices
from vibe.app_server._runtime import HarnessProcess, create_harness_server
from vibe.app_server.client import AppServerClient
from vibe.app_server.models import (
    TextContentBlock,
    UserAnswer,
    UserInputCallbackDetail,
    UserInputCallbackOutput,
    UserQuestionResult,
)
from vibe.app_server.protocol import (
    AppServerResponseError,
    CallbackCallParams,
    CallbackCallResponse,
    CallbackResult,
    CallbackResultParams,
    ClientCapabilities,
    ClientInfo,
    Notification,
    ProtocolErrorCode,
    ServerRequest,
    SessionOptions,
    SessionResumeParams,
    SessionResumeResponse,
    SessionStartParams,
    SessionStartResponse,
    SessionStopParams,
    TurnCompletedParams,
    TurnStartParams,
)
from vibe.app_server.transport import memory_transport_pair

pytestmark = pytest.mark.one_path

_CAPABILITIES = ClientCapabilities(callback_kinds=["user_input"])


async def _connect_over(process_services: ProcessServices) -> AppServerClient:
    client_transport, server_transport = memory_transport_pair()
    harness = await create_harness_server(
        server_transport,
        transport_kind="in_process",
        process=HarnessProcess(services=process_services),
    )
    client = AppServerClient(client_transport, run_peer=harness.serve)
    await client.start()
    await client.initialize(
        ClientInfo(name="backend-contract-test", version="0"), _CAPABILITIES
    )
    await client.notify("initialized")
    return client


def _question_response(
    build_response: Callable[..., httpx.Response], *questions: tuple[str, str]
) -> httpx.Response:
    return build_response(
        "",
        tool_calls=[
            {
                "id": call_id,
                "index": index,
                "function": {
                    "name": "ask_user_question_async",
                    "arguments": json.dumps({
                        "questions": [
                            {
                                "question": question,
                                "options": [{"label": "Yes"}, {"label": "No"}],
                            }
                        ]
                    }),
                },
            }
            for index, (call_id, question) in enumerate(questions)
        ],
    )


def _answer(question: str, answer: str) -> UserInputCallbackOutput:
    return UserInputCallbackOutput(
        result=UserQuestionResult(
            answers=[UserAnswer(question=question, answer=answer)]
        )
    )


def _answer_params(
    session_id: str, callback_id: str, output: UserInputCallbackOutput
) -> CallbackResultParams:
    return CallbackResultParams(
        session_id=session_id,
        result=CallbackResult(
            callback_id=callback_id,
            output=output.model_dump(mode="json", by_alias=True),
        ),
    )


async def _start(client: AppServerClient) -> str:
    started = SessionStartResponse.model_validate(
        await client.request(
            "session/start",
            SessionStartParams(
                agent_config=SessionOptions(enabled_tools=["ask_user_question_async"])
            ),
        )
    )
    session_id = started.state.session.id
    await client.request(
        "turn/start",
        TurnStartParams(
            session_id=session_id, message=[TextContentBlock(text="ask me")]
        ),
    )
    return session_id


async def _until_turn_completed(
    client: AppServerClient,
    incoming: AsyncGenerator[object],
    callbacks: list[CallbackCallParams],
) -> TurnCompletedParams:
    while True:
        message = await asyncio.wait_for(anext(incoming), timeout=5)
        if isinstance(message, ServerRequest) and message.method == "callback/call":
            call = CallbackCallParams.model_validate(message.params)
            callbacks.append(call)
            await client.respond(
                message.id,
                CallbackCallResponse(
                    callback_id=call.callback.callback_id, accepted=True
                ),
            )
        elif isinstance(message, Notification) and message.method == "turn/completed":
            return TurnCompletedParams.model_validate(message.params)


async def _next_callback(
    client: AppServerClient, incoming: AsyncGenerator[object]
) -> CallbackCallParams:
    while True:
        message = await asyncio.wait_for(anext(incoming), timeout=5)
        if isinstance(message, ServerRequest) and message.method == "callback/call":
            call = CallbackCallParams.model_validate(message.params)
            await client.respond(
                message.id,
                CallbackCallResponse(
                    callback_id=call.callback.callback_id, accepted=True
                ),
            )
            return call


def _user_input_detail(call: CallbackCallParams) -> UserInputCallbackDetail:
    detail = call.callback.detail
    assert isinstance(detail, UserInputCallbackDetail)
    return detail


def _last_user_text(body: dict[str, Any]) -> str:
    message = [m for m in body["messages"] if m["role"] == "user"][-1]
    content = message["content"]
    if isinstance(content, str):
        return content
    return " ".join(part.get("text", "") for part in content)


def _pending_tool_result(body: dict[str, Any]) -> bool:
    for message in body["messages"]:
        if message["role"] != "tool":
            continue
        try:
            content = json.loads(message["content"])
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(content, dict) and content.get("pending") is True:
            return True
    return False


@pytest.mark.asyncio
async def test_an_async_answer_resumes_after_turn_end_and_retries_do_not_duplicate(
    backend_contract_mistral_api: respx.Route,
    backend_contract_mistral_response: Callable[..., httpx.Response],
    process_services: ProcessServices,
) -> None:
    backend_contract_mistral_api.mock(
        side_effect=[
            _question_response(
                backend_contract_mistral_response, ("question-1", "Ship it?")
            ),
            backend_contract_mistral_response("Independent work done"),
            backend_contract_mistral_response("Answer received"),
        ]
    )
    client = await _connect_over(process_services)
    incoming = client.incoming()
    try:
        session_id = await _start(client)
        callbacks: list[CallbackCallParams] = []
        await _until_turn_completed(client, incoming, callbacks)

        [asked] = callbacks
        callback_id = asked.callback.callback_id
        assert _user_input_detail(asked).mode == "non_blocking"
        assert len(backend_contract_mistral_api.calls) == 2
        second_body = json.loads(backend_contract_mistral_api.calls[1].request.content)
        assert _pending_tool_result(second_body)
        read = await read_session(client, session_id)
        assert read.state.session.status.type == "idle"
        assert [c.callback_id for c in read.state.active_callbacks] == [callback_id]

        params = _answer_params(session_id, callback_id, _answer("Ship it?", "Yes"))
        await client.request("callback/result", params)
        await _until_turn_completed(client, incoming, [])

        assert len(backend_contract_mistral_api.calls) == 3
        answer_body = json.loads(backend_contract_mistral_api.calls[2].request.content)
        assert "Answer: Yes" in _last_user_text(answer_body)
        assert (await read_session(client, session_id)).state.active_callbacks == []

        await client.request("callback/result", params)
        assert len(backend_contract_mistral_api.calls) == 3
        with pytest.raises(AppServerResponseError) as refused:
            await client.request(
                "callback/result",
                _answer_params(session_id, callback_id, _answer("Ship it?", "No")),
            )
        assert refused.value.error.code is ProtocolErrorCode.CONFLICT
    finally:
        await incoming.aclose()
        await client.close()


@pytest.mark.asyncio
async def test_cancelling_an_async_question_wakes_the_next_turn(
    backend_contract_mistral_api: respx.Route,
    backend_contract_mistral_response: Callable[..., httpx.Response],
    process_services: ProcessServices,
) -> None:
    backend_contract_mistral_api.mock(
        side_effect=[
            _question_response(
                backend_contract_mistral_response, ("question-1", "Ship it?")
            ),
            backend_contract_mistral_response("Independent work done"),
            backend_contract_mistral_response("Continued safely"),
        ]
    )
    client = await _connect_over(process_services)
    incoming = client.incoming()
    try:
        session_id = await _start(client)
        callbacks: list[CallbackCallParams] = []
        await _until_turn_completed(client, incoming, callbacks)
        [asked] = callbacks
        cancelled = UserInputCallbackOutput(
            result=UserQuestionResult(answers=[], cancelled=True)
        )

        await client.request(
            "callback/result",
            _answer_params(session_id, asked.callback.callback_id, cancelled),
        )
        await _until_turn_completed(client, incoming, [])

        body = json.loads(backend_contract_mistral_api.calls[2].request.content)
        text = _last_user_text(body)
        assert "cancelled" in text
        assert "no later answer" in text
        assert (await read_session(client, session_id)).state.active_callbacks == []
    finally:
        await incoming.aclose()
        await client.close()


@pytest.mark.asyncio
async def test_multiple_async_questions_keep_their_own_answers(
    backend_contract_mistral_api: respx.Route,
    backend_contract_mistral_response: Callable[..., httpx.Response],
    process_services: ProcessServices,
) -> None:
    backend_contract_mistral_api.mock(
        side_effect=[
            _question_response(
                backend_contract_mistral_response,
                ("question-1", "Ship it?"),
                ("question-2", "Write tests?"),
            ),
            backend_contract_mistral_response("Independent work done"),
            backend_contract_mistral_response("Tests answered"),
            backend_contract_mistral_response("Ship answered"),
        ]
    )
    client = await _connect_over(process_services)
    incoming = client.incoming()
    try:
        session_id = await _start(client)
        callbacks: list[CallbackCallParams] = []
        await _until_turn_completed(client, incoming, callbacks)
        assert len(callbacks) == 2
        by_question = {
            _user_input_detail(call).request.questions[0].question: call
            for call in callbacks
        }

        await client.request(
            "callback/result",
            _answer_params(
                session_id,
                by_question["Write tests?"].callback.callback_id,
                _answer("Write tests?", "Yes"),
            ),
        )
        await client.request(
            "callback/result",
            _answer_params(
                session_id,
                by_question["Ship it?"].callback.callback_id,
                _answer("Ship it?", "No"),
            ),
        )
        await _until_turn_completed(client, incoming, [])
        await _until_turn_completed(client, incoming, [])

        assert len(backend_contract_mistral_api.calls) == 4
        tests_body = json.loads(backend_contract_mistral_api.calls[2].request.content)
        ship_body = json.loads(backend_contract_mistral_api.calls[3].request.content)
        assert "Question: Write tests?" in _last_user_text(tests_body)
        assert "Answer: Yes" in _last_user_text(tests_body)
        assert "Question: Ship it?" in _last_user_text(ship_body)
        assert "Answer: No" in _last_user_text(ship_body)
    finally:
        await incoming.aclose()
        await client.close()


@pytest.mark.asyncio
async def test_a_pending_async_question_and_its_id_survive_restart(
    backend_contract_persistent_config: None,
    backend_contract_mistral_api: respx.Route,
    backend_contract_mistral_response: Callable[..., httpx.Response],
    process_services: ProcessServices,
) -> None:
    backend_contract_mistral_api.mock(
        side_effect=[
            _question_response(
                backend_contract_mistral_response, ("question-1", "Ship it?")
            ),
            backend_contract_mistral_response("Independent work done"),
            backend_contract_mistral_response("Answered after restart"),
        ]
    )
    first = await _connect_over(process_services)
    incoming = first.incoming()
    try:
        session_id = await _start(first)
        callbacks: list[CallbackCallParams] = []
        await _until_turn_completed(first, incoming, callbacks)
        [asked] = callbacks
        await first.request("session/stop", SessionStopParams(session_id=session_id))
    finally:
        await incoming.aclose()
        await first.close()

    second = await _connect_over(process_services)
    incoming = second.incoming()
    try:
        resumed = SessionResumeResponse.model_validate(
            await second.request(
                "session/resume", SessionResumeParams(session_id=session_id)
            )
        )
        assert resumed.state.session.status.type == "idle"
        restored = await _next_callback(second, incoming)
        assert restored.callback.callback_id == asked.callback.callback_id
        assert _user_input_detail(restored).mode == "non_blocking"

        await second.request(
            "callback/result",
            _answer_params(
                session_id, restored.callback.callback_id, _answer("Ship it?", "Yes")
            ),
        )
        await _until_turn_completed(second, incoming, [])
        body = json.loads(backend_contract_mistral_api.calls[2].request.content)
        assert "Answer: Yes" in _last_user_text(body)
    finally:
        await incoming.aclose()
        await second.close()
