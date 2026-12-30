from __future__ import annotations

from typing import ClassVar

from vibe.core.tools.base import BaseTool, BaseToolConfig, BaseToolState, ToolPermission
from vibe.questions import (
    UserQuestionAsyncResult as AskUserQuestionAsyncResult,
    UserQuestionRequest as AskUserQuestionAsyncArgs,
)


class AskUserQuestionAsyncConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ALWAYS


class AskUserQuestionAsync(
    BaseTool[
        AskUserQuestionAsyncArgs,
        AskUserQuestionAsyncResult,
        AskUserQuestionAsyncConfig,
        BaseToolState,
    ]
):
    description: ClassVar[str] = (
        "Ask the user non-blocking questions and continue independent work."
    )
