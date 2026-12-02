# src/infrastructure/adapters/llm/chat_advisor.py
"""把一句话答了 —— ChatAdvisor 端口的实现（闲聊那条链）。

**循环本身在 `tool_loop.py`**（plan 把"工具循环的实现"列在共用那一栏）：
这里只负责这一条链自己的东西 —— system 段、温度、purpose、以及把共用的
`ToolRun` 翻成这条链的 `ChatToolTrace`。

**工具表可以是空的**（这一版就是）：循环照样跑，只是不会有工具轮。
**协议见 `tool_loop.py`**（原生 function calling；到上限终止；重复查法挡住）；
这条链要的就是**模型最后那条消息**（一段能发出去的话）。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.chat_result import ChatToolTrace
from src.application.ports.chat_advisor import ChatDraft, ChatTool
from src.application.ports.llm_client import LlmClient
from src.infrastructure.adapters.llm.prompt_templates import (
    build_chat_system,
    build_chat_user,
)
from src.infrastructure.adapters.llm.tool_loop import (
    read_answer,
    run_tool_loop,
    text_of_answer,
)

DEFAULT_TEMPERATURE = 0.7
PURPOSE = "chat"
# 最多两个工具轮（到上限就终止，不再"收工具逼作答"）。闲聊不是查案，
# 绕三圈还没答完，用户早就不看了。
MAX_TOOL_ROUNDS = 2


class LlmChatAdvisor:
    """只依赖 LlmClient 端口，换模型不用动这里。"""

    def __init__(
        self,
        client: LlmClient,
        *,
        temperature: float = DEFAULT_TEMPERATURE,
        max_turns: int = MAX_TOOL_ROUNDS,
    ) -> None:
        self._client = client
        self._temperature = temperature
        self._max_turns = max_turns

    @property
    def model(self) -> str:
        return self._client.model

    def answer(self, question: str, *, tools: Sequence[ChatTool] = ()) -> ChatDraft:
        result = run_tool_loop(
            self._client,
            system=build_chat_system(),
            user=build_chat_user(question),
            tools=tools,
            max_turns=self._max_turns,
            temperature=self._temperature,
            purpose=PURPOSE,
            answer_hint='最终答案就是你要说的那段话本身（不用套 json）。',
        )
        content, error, warnings = read_answer(result)
        # 这条链要的是**一段能发出去的话**（模型最后那条消息；套不套 json 都认）
        content = text_of_answer(content) if content else content
        return ChatDraft(
            content=content,
            tool_calls=tuple(
                ChatToolTrace(
                    round=run.round,
                    name=run.name,
                    arguments=run.arguments,
                    returned=run.returned,
                    elapsed_ms=run.elapsed_ms,
                    error=run.error,
                    items=run.items,
                    counts=run.counts,
                )
                for run in result.tool_runs
            ),
            rounds=len(result.rounds),
            model=self.model,
            elapsed_ms=result.elapsed_ms,
            error=error,
            warnings=warnings,
        )


__all__ = ["DEFAULT_TEMPERATURE", "MAX_TOOL_ROUNDS", "PURPOSE", "LlmChatAdvisor"]
