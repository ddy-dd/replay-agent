# src/application/ports/agent_session.py
"""人机确认的**待答状态** —— "我问了你一句，还没等到回答"。

**只存恢复所需的三样**（2026-10-24 你定的）：

    question  —— 问的是什么（再问他一遍/给他看都用它）
    original  —— 你最初那句话（恢复时重跑主 Agent 要带上）
    asks      —— 已经问过几次（一个任务最多 3 轮）

**不存半个循环**：你答完之后是**新起一轮主 Agent**（把"我问过什么、你答了什么"
写进 prompt），不是把上次的 messages + 工具账本接回去 —— 后者要存的东西多、也脆。

这个**状态**只管一个会话一条（`chat_id` 做主键）：新问题覆盖旧的 —— 一个会话同时
只可能等一个回答，多了你也答不过来。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class AgentSession:
    chat_id: str
    question: str
    original: str = ""
    options: tuple[str, ...] = field(default=())
    asks: int = 0
    created_at: datetime | None = None
    expires_at: datetime | None = None

    def to_detail(self) -> dict[str, object]:
        return {
            "chat_id": self.chat_id,
            "question": self.question,
            "original": self.original,
            "options": list(self.options),
            "asks": self.asks,
        }


__all__ = ["AgentSession"]
