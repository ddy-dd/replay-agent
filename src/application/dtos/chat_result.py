# src/application/dtos/chat_result.py
"""闲聊 / 问答那一条链的结果。

**它跟另外两条链都不一样**，所以单独一份 DTO、一份 prompt、一份 run 记录
（plan §3.1 那条硬线：三条链不共用状态和提示词）：

- 回复链：有**发送对象**（替谁写话），产出候选；
- 旅游链：有**要排的行程**，产出 brief / 计划；
- 这条：既没有对象也没有行程 —— 用户问什么就答什么，需要的时候**能自己调工具**
  （function call / MCP）。所以它唯一的"材料"就是那句话本身加它自己查回来的东西。

**"工具能调"和"有工具可调"是两回事**：这一版循环就位（`rounds` / `tool_calls`
都记），但工具表是空的 —— MCP 还没接（plan 里还停在探针），记忆检索要指定人名。
等接上就往 `tools=` 里挂，这里一行不用改。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChatToolTrace:
    """模型自己调的一次工具。**跟回复链那份长得像，但不共用** —— 两条链的
    DTO 各自一份，改这条不会牵动那条。"""

    round: int
    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    returned: str = ""          # 工具回的那段原文（已经截短）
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
class ChatReply:
    """一次问答的结果。"""

    question: str = ""
    answer: str = ""
    channel: str = ""            # wecom / openclaw / cli —— 只用来记账
    model: str = ""
    elapsed_ms: int = 0
    rounds: int = 0              # 问了模型几轮（工具轮也算），1 = 没调工具
    tool_calls: tuple[ChatToolTrace, ...] = ()
    # 非空 = 没答成。**没配 key 也走这里**（那种情况入口会退回那句老死文本，
    # 不装作答了）
    blocked_reason: str = ""
    warnings: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return bool(self.answer.strip())

    def to_detail(self) -> dict[str, object]:
        """留给 `job_run` 的那份。字段清单写在这儿，命令行/页面看到的是同一份。"""
        return {
            "question": self.question,
            "answer": self.answer,
            "channel": self.channel,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "rounds": self.rounds,
            "tool_calls": [call.to_detail() for call in self.tool_calls],
            "blocked_reason": self.blocked_reason,
            "warnings": list(self.warnings),
        }


__all__ = ["ChatReply", "ChatToolTrace"]
