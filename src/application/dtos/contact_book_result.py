# src/application/dtos/contact_book_result.py
"""底册用例交出去的东西 —— 每个数都能对应到"谁"。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from src.domain.entities.known_contact import KnownContact
from src.domain.repositories.contact_book_repo import ProbeSummary, RosterUpdate


@dataclass(frozen=True)
class RosterRefreshResult:
    """照一张通讯录快照的结果。"""

    update: RosterUpdate = field(default_factory=RosterUpdate)
    skipped: tuple[tuple[str, str], ...] = ()   # (显示名, 为什么没入册)
    probe: ProbeSummary | None = None           # 顺带探了一轮的话，也带上

    @property
    def newcomers(self) -> tuple[KnownContact, ...]:
        """**新加的联系人** —— 底册存在的全部意义就是这个。"""
        return self.update.added


@dataclass(frozen=True)
class ProbeEvent:
    """探测进行到某一个人。给进度条用的 —— 首次要连查两千多个人，不能闷着。"""

    index: int                       # 第几个（从 1 开始）
    total: int
    contact: KnownContact
    last_message_at: datetime | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


__all__ = ["ProbeEvent", "RosterRefreshResult"]
