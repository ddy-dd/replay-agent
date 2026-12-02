# src/application/dtos/progress.py
"""一条进度：**某个动作刚做完了**，先给出口一句短话，别让用户对着空窗口等。

只有四个字段（`stage / text / at / elapsed_ms`）：够后台按步骤摆出来，也够出口
直接发一句。`text` 只报动作和结果 —— 不贴聊天原文、不贴画像、不贴 key。

`stage` 用下面这几个常量；旅游链还没接的那些（`tool` / `mcp` / `validated`）
先留名字，接上时直接用，不再临时发明一套。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

ACK = "ack"              # 刚收到消息（入口自己的 ACK 就是）
ROUTED = "routed"        # 分到哪条链
PARSED = "parsed"        # 拆句完成 / 没听懂
MEMORY = "memory"        # 记忆检索完成
TOOL = "tool"            # function call 完成
MCP = "mcp"              # 地图 / 天气等 MCP 调用完成
VALIDATED = "validated"  # 校验完成
FAILED = "failed"        # 某一步失败

STAGES = (ACK, ROUTED, PARSED, MEMORY, TOOL, MCP, VALIDATED, FAILED)


@dataclass(frozen=True)
class ProgressEvent:
    stage: str
    text: str
    at: datetime
    elapsed_ms: int

    def to_detail(self) -> dict[str, object]:
        """进 `job_run.detail_json.progress` 的形状。时间用 ISO 文本 —— 库里的
        detail 是 JSON，存 datetime 读回来只会变成一串没人认识的数字。"""
        return {
            "stage": self.stage,
            "text": self.text,
            "at": self.at.isoformat(timespec="seconds"),
            "elapsed_ms": self.elapsed_ms,
        }


__all__ = [
    "ACK",
    "FAILED",
    "MCP",
    "MEMORY",
    "PARSED",
    "ProgressEvent",
    "ROUTED",
    "STAGES",
    "TOOL",
    "VALIDATED",
]
