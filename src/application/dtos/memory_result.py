# src/application/dtos/memory_result.py
"""「搜记忆」那一条链的结果（2026-10-22 加的第三个专门入口）。

用户**明确让查某个人说过什么**时走这条：认人 → agent 自己决定查几次 RAG / 库 →
写成一段回答。跟闲聊那条的区别只有一个：**它手上有这个人的记忆工具**，
回答必须是查出来的，不是聊出来的。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MemoryToolTrace:
    """agent 自己调的一次记忆检索。**各条链的 trace 各自一份**（改这条不牵动别的链）。"""

    round: int
    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    returned: str = ""
    elapsed_ms: int = 0
    error: str = ""
    # 工具回的那几条（每条自带 `source`：`rag` = RAG 记忆库检索回来的旧事；
    # 有的旧事下面挂着 `quotes` = 这条结论对应的聊天原文）
    items: tuple[dict, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)

    def to_detail(self) -> dict[str, object]:
        return {
            "round": self.round,
            "name": self.name,
            "arguments": self.arguments,
            "returned": self.returned,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "counts": dict(self.counts),
            "items": list(self.items),
        }


@dataclass(frozen=True)
class MemoryAnswer:
    """一次「搜记忆」的结果。"""

    asked_for: str = ""          # 你原话里的称呼
    contact: str = ""            # 解析到的显示名
    session_id: str = ""
    question: str = ""           # 要查什么（你点名的重点，或原话）
    answer: str = ""             # 模型用查到的记录写的那段
    tool_calls: tuple[MemoryToolTrace, ...] = ()
    rounds: int = 0
    model: str = ""
    elapsed_ms: int = 0
    blocked_reason: str = ""     # 非空 = 没查成（撞名 / 没这个人 / 模型没读成）
    candidates: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return bool(self.answer.strip())

    @property
    def needs_clarification(self) -> bool:
        return bool(self.candidates)

    def to_detail(self) -> dict[str, object]:
        return {
            "asked_for": self.asked_for,
            "contact": self.contact,
            "session_id": self.session_id,
            "question": self.question,
            "answer": self.answer,
            "tool_calls": [call.to_detail() for call in self.tool_calls],
            "rounds": self.rounds,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "blocked_reason": self.blocked_reason,
            "candidates": list(self.candidates),
            "warnings": list(self.warnings),
        }


__all__ = ["MemoryAnswer", "MemoryToolTrace"]
