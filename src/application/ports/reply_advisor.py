# src/application/ports/reply_advisor.py
""""写回复的人"端口 —— 应用层只管要几条候选，不管 prompt 长什么样、模型是谁。

跟 ProfileAnalyst 分开，是因为这两件事的取向不一样：读对话要**保守**（拿不准的
一律不写），写回复要**敢开口**（用户要的是能用的句子）。温度、模型、prompt 都不同，
混在一个端口里迟早互相拖累。

实现见 infrastructure/adapters/llm/reply_advisor.py。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from src.application.dtos.reply_result import ReplyBrief, ReplyDraft, ToolTrace


@runtime_checkable
class ReplyTool(Protocol):
    """模型能主动调的一个工具 —— **按 run 构造，没有全局注册表**。

    `spec` 是 OpenAI `tools` 里的那一项；`run` 收模型给的参数、交一段 json 字符串。
    工具自己负责边界（比如 `search_memory` 只查当前这个人）。

    实现见 `application/use_cases/reply_memory_tool.py`（`SearchMemoryTool`，目前唯一的工具）。
    """

    @property
    def spec(self) -> dict:
        """OpenAI 工具声明的 `{"type": "function", "function": {...}}`。"""

    def run(self, arguments: dict[str, object]) -> str:
        """执行一次，返回能塞进 `role=tool` 的 json 字符串。"""


@runtime_checkable
class ReplyAdvisor(Protocol):
    """给几条候选回复（失败的实现细节由 LlmError 抛出）。

    实现见 `infrastructure/adapters/llm/reply_advisor.py`（`LlmReplyAdvisor`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（展示、回溯用）。"""

    def suggest(
        self,
        brief: ReplyBrief,
        *,
        count: int = 3,
        tools: Sequence[ReplyTool] = (),
        on_tool: Callable[[ToolTrace], None] | None = None,
    ) -> ReplyDraft:
        """给几条候选。

        一条都写不出来是正常结果，不要硬凑。**这个说法会伤人**时别照写，
        把原因和替代方向放进 ReplyDraft.refusal 交回来 —— 认错、表白、拒绝人、
        谈钱、摊牌都不属于这一类，照常写。

        `tools` 是这一轮允许模型主动调的工具（这一版只有查记忆）；`on_tool`
        在每次工具**执行完**回调一次，给入口发进度用。工具失败不抛出去，
        把错误交回模型，让它决定还要不要继续。
        """
