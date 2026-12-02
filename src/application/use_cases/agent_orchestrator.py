# src/application/use_cases/agent_orchestrator.py
"""主 Agent：**"用哪个能力"交给模型决定**，不再靠一张规则表一次分死。

2026-10-24 你提的结构：一个主 Agent + 几个子 Agent，需要的时候主 Agent 去调它们。
这一层就是那个"主"，它自己不做具体活，只做三件事：

1. 听懂这句话要干什么（闲聊就自己答，要干活就挑子 Agent）；
2. **可以连调多个子 Agent**（"查一下她说过想去哪，然后帮我排个行程"）；
3. 子 Agent 报错、或者它拿不准，**如实说**，不拿另一条链的产物顶上。

**循环是共用的那套**（`tool_loop.py`：每轮一个 json、`action` 三选一、轮数上限、
重复调用检测、进上下文的只有摘要）—— 不需要另写一套 agent 框架，子 Agent 在它眼里
就是几个工具。

**它不认识任何一条链**：`advisor`（prompt + 模型）和 `tools`（子 Agent）都是入口层
装好传进来的。所以"子 Agent 是哪个进程、要不要开数据库、用哪家模型"这一层全不知道。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import datetime

from src.application.dtos.agent_result import AgentResult, AgentToolRun
from src.application.dtos.progress import TOOL, ProgressEvent
from src.application.ports.agent_advisor import AgentAdvisor
from src.application.ports.agent_tool import AgentTool
from src.application.ports.progress import ProgressSink


class AgentOrchestrator:
    """把"跑一轮主 Agent"收成一个用例：发进度、翻结果，别的都交给 advisor。"""

    def __init__(
        self,
        *,
        advisor: AgentAdvisor,
        tools: Sequence[AgentTool],
        progress: ProgressSink | None = None,
    ) -> None:
        self._advisor = advisor
        self._tools = tuple(tools)
        self._progress = progress

    @property
    def model(self) -> str:
        return self._advisor.model

    def run(
        self,
        question: str,
        *,
        done: Sequence[str] = (),
        asked: str = "",
        answer: str = "",
        asks_left: int | None = None,
        trip: str = "",
        progress: ProgressSink | None = None,
    ) -> AgentResult:
        """跑一轮。**不抛异常**：没答成也回一个 `AgentResult`（`failed` / `reason` 有原因）。

        `done` / `asked` / `answer` 原样交给 advisor —— 后者拼 prompt 时用得上
        （人机确认恢复、以及"这件事已经拿到了别再派"那份清单）。
        `trip` 是这个会话**进行中的行程**（一行字，没有就是空串）：只当线索用，
        真正的槽位在 `travel_session` 里，由旅游子 Agent 自己读。
        """
        sink = progress if progress is not None else self._progress
        started = time.monotonic()

        def on_tool(run: AgentToolRun) -> None:
            # **子 Agent 刚跑完就发**（不是等整轮结束再回放）：用户那边能看出
            # "它在替我查 / 在排"。挡回去的（重复 / 超上限）没执行，不发。
            if run.error or run.refused:
                return
            _emit(sink, TOOL, f"交给「{run.name}」了",
                  int((time.monotonic() - started) * 1000))

        draft = self._advisor.run(
            question, tools=self._tools, done=done, asked=asked, answer=answer,
            asks_left=asks_left, trip=trip, on_tool=on_tool,
        )
        result = AgentResult(
            text=draft.text,
            question=draft.question,
            options=draft.options,
            failed=draft.failed,
            reason=draft.reason,
            tool_runs=draft.tool_runs,
            rounds=draft.rounds,
            model=draft.model or self._advisor.model,
            elapsed_ms=draft.elapsed_ms,
            warnings=draft.warnings,
        )
        return result


def _emit(sink: ProgressSink | None, stage: str, text: str, elapsed_ms: int) -> None:
    if sink is None:
        return
    try:
        sink.emit(
            ProgressEvent(
                stage=stage, text=text, at=datetime.now(), elapsed_ms=elapsed_ms
            )
        )
    except Exception:  # noqa: BLE001 —— 进度是旁路，不许带走答案
        pass


__all__ = ["AgentOrchestrator"]
