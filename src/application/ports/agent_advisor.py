# src/application/ports/agent_advisor.py
"""「把一句话交给主 Agent 处理」这个端口 —— 应用层只管要个结果，不管 prompt 长什么样。

跟另外四个 advisor（回复 / 闲聊 / 搜记忆 / 旅游）一个形状：**用例调它，适配器实现它**。
区别只有一个：它的工具表是**子 Agent**（`AgentTool`），由调用方装好传进来 ——
这一层（和它的实现）不认识"旅游""查记忆"这些概念，只认 spec/run/digest。

实现见 `infrastructure/adapters/llm/agent_advisor.py`。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from src.application.dtos.agent_result import AgentStep, AgentToolRun
from src.application.ports.agent_tool import AgentTool


@dataclass(frozen=True)
class AgentDraft:
    """适配器读完那一轮交回来的东西（**已经翻成这条链自己的类型**）。"""

    text: str = ""
    # **人机确认**：`question` 非空 = 这一轮停在"问用户"上（不是失败）
    question: str = ""
    options: tuple[str, ...] = ()
    failed: bool = False
    reason: str = ""
    model: str = ""
    elapsed_ms: int = 0
    tool_runs: tuple[AgentToolRun, ...] = ()
    rounds: tuple[AgentStep, ...] = ()
    warnings: tuple[str, ...] = field(default=())


@runtime_checkable
class AgentAdvisor(Protocol):
    """主 Agent 的"问模型下一轮怎么走"。

    实现见 `infrastructure/adapters/llm/agent_advisor.py`（`LlmAgentAdvisor`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（展示、回溯用）。"""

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
        """跑一轮主 Agent。**不抛异常**：没答成也回一份 `AgentDraft`（`failed` 里有原因）。

        `done` 是**已完成清单**（之前同样入参拿到的结论摘要），`asked` / `answer`
        是"上一轮我问了什么、他怎么答的"（人机确认恢复时用）。
        `trip` 是这个会话进行中的行程（一行字，没有就是空串）。

        `on_tool`：**每跑完一个子 Agent 就回调一次**（不是等整轮结束再回放）——
        入口拿它发"交给 X 了"的进度。挡回去的（重复 / 超一轮上限）不回调。
        """


__all__ = ["AgentAdvisor", "AgentDraft"]
