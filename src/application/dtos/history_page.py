# src/application/dtos/history_page.py
"""wechat-cli history 的一次拉取结果 —— 应用层与基础设施层共用的 DTO。"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.chat_message import ChatMessage


@dataclass(frozen=True)
class HistoryPage:
    """一次 history 查询的结果。

    messages 之外的三个元组用于排查数据质量问题，正常时都为空：
    failures  —— wechat-cli 自己报的查询失败（分表损坏等）
    unparsed  —— 无法反解析成 ChatMessage 的原始行
    """

    session_id: str
    display_name: str
    is_group: bool
    messages: tuple[ChatMessage, ...] = ()
    failures: tuple[str, ...] = ()
    unparsed: tuple[str, ...] = ()

    @property
    def count(self) -> int:
        return len(self.messages)

    @property
    def warnings(self) -> tuple[str, ...]:
        return self.failures + tuple(f'无法解析: {line[:80]}' for line in self.unparsed)
