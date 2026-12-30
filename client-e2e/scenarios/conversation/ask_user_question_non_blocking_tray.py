"""Non-blocking questions wait in a tray while the composer keeps its draft."""

from __future__ import annotations

from e2e.app_server.events import (
    ask_user_question,
    ask_user_question_added,
    turn_started,
    user_msg,
)
from e2e.app_server.scenario import Timeline, take_snapshot

env = {"VIBE_INPUT_GRACE_PERIOD_MS": "0", "VIBE_TYPING_GRACE_PERIOD_MS": "0"}
handshake = {"callback/result": {"accepted": True}}
request_methods = {"callback/result"}
screen_contains = ("independent draft",)
screen_excludes = ("questions waiting",)

_FIRST = "Ship the release?"
_SECOND = "Write tests?"
_SHIFT_LEFT = "\x1b[1;2D"


def _questions(question: str) -> list[dict[str, object]]:
    return [{"question": question, "options": [{"label": "Yes"}, {"label": "No"}]}]


timeline: Timeline = [
    "work while I decide\r",
    turn_started(),
    user_msg("work while I decide"),
    ask_user_question_added(
        _questions(_FIRST), callback_id="async-1", mode="non_blocking"
    ),
    ask_user_question(
        _questions(_FIRST), callback_id="async-1", request_id=9001, mode="non_blocking"
    ),
    ask_user_question_added(
        _questions(_SECOND), callback_id="async-2", mode="non_blocking"
    ),
    ask_user_question(
        _questions(_SECOND), callback_id="async-2", request_id=9002, mode="non_blocking"
    ),
    "independent draft",
    take_snapshot("tray"),
    _SHIFT_LEFT,
    "1",
    _SHIFT_LEFT,
    "2",
]
