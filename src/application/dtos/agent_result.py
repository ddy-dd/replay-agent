# src/application/dtos/agent_result.py
"""主 Agent 这一轮的产出 —— **跟哪条链、用哪家模型都无关**。

`AgentToolRun` / `AgentStep` 在这里重新写一遍，不是为了好看：`tool_loop` 里的
`ToolRun` / `AgentRound` 是基础设施层的类型，而这一层（application）不许 import 它。
适配器负责翻译（`adapters/llm/agent_advisor.py`），翻译的时候就顺手把"要摆到页面上
的那几个字段"挑出来 —— 跟回复链的 `ToolTrace` / `ModelTrace` 一个道理。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AgentToolRun:
    """主 Agent 调子 Agent 的一次记录。**只留结论**（`digest`），原文在子 Agent 自己的流水里。"""

    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    digest: str = ""
    error: str = ""
    refused: str = ""      # 非空 = 没执行（重复调用被挡 / 超出本轮上限）
    elapsed_ms: int = 0

    def to_detail(self) -> dict[str, object]:
        return {
            "name": self.name,
            "arguments": dict(self.arguments),
            "digest": self.digest,
            "error": self.error,
            "refused": self.refused,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class AgentStep:
    """主 Agent 的一轮（挑子 Agent / 收尾 / 终止）。"""

    round: int
    action: str = ""
    calls: int = 0
    refused: int = 0
    elapsed_ms: int = 0
    note: str = ""


@dataclass(frozen=True)
class AgentResult:
    """这一轮的结果。`delegated` = 真正跑起来的子 Agent 名字。"""

    text: str = ""
    # **人机确认**：`question` 非空 = 这一轮停下来问用户（不是失败）
    question: str = ""
    options: tuple[str, ...] = ()
    failed: bool = False
    reason: str = ""
    tool_runs: tuple[AgentToolRun, ...] = ()
    rounds: tuple[AgentStep, ...] = ()
    model: str = ""
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.text.strip()) and not self.failed

    @property
    def delegated(self) -> tuple[str, ...]:
        return tuple(run.name for run in self.tool_runs if not run.error and not run.refused)

    def to_detail(self) -> dict[str, object]:
        return {
            "answer": self.text,
            "question": self.question,
            "options": list(self.options),
            "delegated": list(self.delegated),
            "failed": self.failed,
            "reason": self.reason,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "rounds": len(self.rounds),
            "warnings": list(self.warnings),
            "tool_calls": [run.to_detail() for run in self.tool_runs],
        }


__all__ = ["AgentResult", "AgentStep", "AgentToolRun"]
