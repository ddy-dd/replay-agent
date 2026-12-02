# src/application/ports/memory_advisor.py
"""「按用户点名的事，查这个人的记录再答」端口。

跟另外两条链的 advisor 分开：这条的唯一材料是**查出来的记录**，所以它的核心
要求只有一条 —— **只说查到的**，查不到就说查不到。

实现见 infrastructure/adapters/llm/memory_advisor.py。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class MemoryDraft:
    content: str = ""
    tool_calls: tuple = ()          # MemoryToolTrace（由适配器填）
    rounds: int = 0
    model: str = ""
    elapsed_ms: int = 0
    error: str = ""
    warnings: tuple[str, ...] = field(default=())


@runtime_checkable
class MemoryAdvisor(Protocol):
    """查完再答。

    实现见 `infrastructure/adapters/llm/memory_advisor.py`（`LlmMemoryAdvisor`）。
    """

    @property
    def model(self) -> str: ...

    def answer(self, *, question: str, tools: Sequence[object] = ()) -> MemoryDraft:
        """`question` 是用户点名的要查的事（可能是空的 —— 那就查这个人最近的事）。

        **没有 `contact` 参数**：会话是调用方认人之后锁定的（工具绑死 session_id），
        模型不需要知道是谁 —— 知道了会把名字塞进 query，捞回一堆提到名字的废话。
        """
