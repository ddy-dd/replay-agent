# src/infrastructure/adapters/llm/memory_advisor.py
"""查完再答的适配器（「搜记忆」那条链）。

循环还是共用那个（`tool_loop.py`）；这里只管这条链的 system 段、温度、purpose，
以及把共用的 `ToolRun` 翻成这条链的 `MemoryToolTrace`。

温度比闲聊低：这是**回忆**，不是聊天 —— 稳一点，少发挥。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.memory_result import MemoryToolTrace
from src.application.ports.llm_client import LlmClient
from src.application.ports.memory_advisor import MemoryDraft
from src.infrastructure.adapters.llm.prompt_templates import (
    build_memory_system,
    build_memory_user,
)
from src.infrastructure.adapters.llm.tool_loop import (
    read_answer,
    run_tool_loop,
    text_of_answer,
)

DEFAULT_TEMPERATURE = 0.3
PURPOSE = "memory"
# 两个工具轮够用：一次按点名的说法查，一次换句话补；再查下去就是在绕圈了。
MAX_TOOL_ROUNDS = 2


class LlmMemoryAdvisor:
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

    def answer(self, *, question: str, tools: Sequence[object] = ()) -> MemoryDraft:
        # **不把"要查的人"给模型**：会话是程序锁定的，给了它会塞进 query（见 prompt 那段注释）
        result = run_tool_loop(
            self._client,
            system=build_memory_system(),
            user=build_memory_user(question=question),
            tools=tools,
            max_turns=self._max_turns,
            temperature=self._temperature,
            purpose=PURPOSE,
            answer_hint='最终答案就是你要说的那段话本身（不用套 json）。',
        )
        content, error, warnings = read_answer(result)
        # 这条链要的是**一段能发出去的话**（模型最后那条消息；套不套 json 都认）
        content = text_of_answer(content) if content else content
        return MemoryDraft(
            content=content,
            tool_calls=tuple(
                MemoryToolTrace(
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


__all__ = ["DEFAULT_TEMPERATURE", "MAX_TOOL_ROUNDS", "PURPOSE", "LlmMemoryAdvisor"]
