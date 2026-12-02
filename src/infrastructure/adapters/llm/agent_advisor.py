# src/infrastructure/adapters/llm/agent_advisor.py
"""主 Agent 的实现：**一段 prompt + 共用的工具循环**，多出来的只有"翻译"这一步。

跟另外四个 advisor 一样只依赖 `LlmClient`；区别是工具表由调用方给（子 Agent）。
翻译那一半（`ToolRun`/`AgentRound` → 这条链的 `AgentToolRun`/`AgentStep`）放在这儿，
是因为那些类型在基础设施层、而 DTO 在 application 层 —— **方向不能反**。

两个"没答成"要分开（跟回复链一个口径）：
- `action=error`：**模型自己说做不下去**（含用到轮数上限被终止）—— 有意的结果；
- `text` 空：电路上的事（调用挂了 / 格式坏了）—— 这一轮真的没跑成。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from src.application.dtos.agent_result import AgentStep, AgentToolRun
from src.application.ports.agent_advisor import AgentDraft
from src.application.ports.agent_tool import AgentTool
from src.application.ports.llm_client import LlmClient
from src.infrastructure.adapters.llm.prompt_templates import (
    build_agent_system,
    build_agent_user,
)
from src.infrastructure.adapters.llm.tool_loop import (
    ACTION_ASK,
    ACTION_ERROR,
    ToolRun,
    read_answer,
    run_tool_loop,
    text_of_answer,
)

PURPOSE = "agent"
# 主 Agent 的轮数：它一轮只挑 1~2 个子 Agent，"查 → 排 → 补一句" 4 轮够。
DEFAULT_MAX_TURNS = 4
# 温度跟写回复接近（它要说得像个人），但别太高 —— 它还要传名字、传要求，抄错就糟。
DEFAULT_TEMPERATURE = 0.3
# 这条链最终答案要长什么样（原生工具下，答案是模型最后那条消息）
ANSWER_HINT = (
    "最终答案就是你要发给用户的那段话本身（不用套 json）。"
    "**子 Agent 给的东西照原样摆进去**（行程那种整段贴，别改写它给的分钟数/价格）；"
    "拿不准的、缺的信息，直接在这段话里问用户。"
)


class LlmAgentAdvisor:
    def __init__(
        self,
        client: LlmClient,
        *,
        max_turns: int = DEFAULT_MAX_TURNS,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> None:
        self._client = client
        self._max_turns = max_turns
        self._temperature = temperature

    @property
    def model(self) -> str:
        return self._client.model

    def run(
        self,
        question: str,
        *,
        tools: Sequence[AgentTool],
        done: Sequence[str] = (),
        asked: str = "",
        answer: str = "",
        asks_left: int | None = None,
        trip: str = "",
        on_tool: Callable[[AgentToolRun], None] | None = None,
    ) -> AgentDraft:
        started = time.monotonic()

        def report_tool(run: ToolRun) -> None:
            # **每跑完一个子 Agent 就报**：入口拿它发"交给 X 了"，不是等整轮结束
            if on_tool is not None:
                on_tool(_tool_run(run))

        result = run_tool_loop(
            self._client,
            system=build_agent_system(),
            user=build_agent_user(
                question=question, done=done, asked=asked, answer=answer,
                asks_left=asks_left, trip=trip,
            ),
            tools=tools,
            max_turns=self._max_turns,
            temperature=self._temperature,
            purpose=PURPOSE,
            answer_hint=ANSWER_HINT,
            # **只有主 Agent 能反问**（2026-10-24）：别的链的 prompt 里没这一条，
            # 它们吐了也会被当成格式不合（见 `tool_loop` 里那道 guard）。
            allow_ask=True,
            on_tool=report_tool if on_tool is not None else None,
        )
        text, error, warnings = read_answer(result)
        text = text_of_answer(text) if text else ""
        elapsed = int((time.monotonic() - started) * 1000)

        runs = tuple(_tool_run(run) for run in result.tool_runs)
        steps = tuple(
            AgentStep(
                round=item.round, action=item.action, calls=item.calls,
                refused=item.refused, elapsed_ms=item.elapsed_ms, note=item.note,
            )
            for item in result.rounds
        )

        if result.action == ACTION_ASK:
            # **停下来问用户**：不是失败，也不是答案 —— 壳那边会把它发出去并存起来
            return AgentDraft(
                question=result.question, options=result.options,
                model=self.model, elapsed_ms=elapsed, tool_runs=runs, rounds=steps,
                warnings=tuple(warnings),
            )
        if result.action == ACTION_ERROR:
            # **有意的结果**：模型自己说做不下去（含轮数用尽被终止）
            return AgentDraft(
                text=text, failed=True, reason=result.reason or error,
                model=self.model, elapsed_ms=elapsed, tool_runs=runs, rounds=steps,
                warnings=tuple(warnings),
            )
        if not text:
            # 电路上的失败（调用挂了 / 格式坏了）—— 这一轮真的没跑成
            return AgentDraft(
                failed=True, reason=error or result.error or "主助手这一轮没答上来",
                model=self.model, elapsed_ms=elapsed, tool_runs=runs, rounds=steps,
                warnings=tuple(warnings),
            )
        return AgentDraft(
            text=text, model=self.model, elapsed_ms=elapsed,
            tool_runs=runs, rounds=steps, warnings=tuple(warnings),
        )


def _tool_run(run: ToolRun) -> AgentToolRun:
    """共用的 `ToolRun` → 这条链的 `AgentToolRun`（只留结论，原文在子 Agent 流水里）。"""
    return AgentToolRun(
        name=run.name,
        arguments=dict(run.arguments),
        digest=run.digest,
        error=run.error,
        refused=run.refused,
        elapsed_ms=run.elapsed_ms,
    )


__all__ = [
    "ANSWER_HINT",
    "DEFAULT_MAX_TURNS",
    "DEFAULT_TEMPERATURE",
    "PURPOSE",
    "LlmAgentAdvisor",
]
