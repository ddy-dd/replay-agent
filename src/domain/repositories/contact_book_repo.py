# src/domain/repositories/contact_book_repo.py
"""联系人底册的仓储接口。

底册和画像**不用同一张账**，因为它们的性质不一样：

- 画像是"一次渲染的产物"，一次存一份版本快照，可以回滚、可以对比；
- 底册是"通讯录当前的样子"，一个人一行，**只覆盖不追加** ——
  我关心的是"现在我的通讯录里有没有他"，不是"他哪天进来又哪天没了"。

唯一要留的历史是 `first_seen_at`：第一次见到这个 username 的时间。
它就是"新人还是老人"的答案 —— 以后哪天冒出一个**没见过的** username，
那才是我新加的联系人；见过的哪怕一年没说话，也只是个老人。

实现见 infrastructure/persistence/contact_book_repo_impl.py（SQLite）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from src.domain.entities.known_contact import KnownContact


@dataclass(frozen=True)
class RosterUpdate:
    """照完一张快照的结果。`added` 是重点 —— 那才是"新加的联系人"。"""

    total: int = 0
    added: tuple[KnownContact, ...] = ()
    refreshed: int = 0


@dataclass(frozen=True)
class ProbeSummary:
    """一轮探测的结果。失败的那些**没有**被记成"没聊过"，只是留待下轮重试。"""

    attempted: int = 0
    found: tuple[KnownContact, ...] = field(default=())
    empty: tuple[KnownContact, ...] = field(default=())
    failed: tuple[tuple[KnownContact, str], ...] = field(default=())

    @property
    def remaining_hint(self) -> str:
        if not self.failed:
            return ""
        return f"{len(self.failed)} 个人这次没探成功，下轮自动重试"


class ContactBookRepository(ABC):
    """通讯录底册的持久化端口。"""

    @abstractmethod
    def observe(self, contacts: Sequence[KnownContact], *, now: datetime) -> RosterUpdate:
        """照一张通讯录快照：新面孔入册，老面孔刷昵称/备注。

        **不碰探测结果**（`last_message_at` / `probed_at`）—— 那是探测写的，
        通讯录刷新只负责"有哪些人、叫什么"，两者互不干扰。
        """

    @abstractmethod
    def list_all(self) -> list[KnownContact]:
        """底册全部。"""

    @abstractmethod
    def get(self, username: str) -> KnownContact | None:
        """按 wxid 取一个人，不在册返回 None。"""

    @abstractmethod
    def pending_probe(self, limit: int = 0) -> list[KnownContact]:
        """还没探过的人（含上次探失败的）。limit<=0 表示不限。

        这个集合天然支持**断点续跑**：探一个存一个，重跑时探过的不会再进来。
        """

    @abstractmethod
    def mark_probed(
        self,
        username: str,
        *,
        last_message_at: datetime | None,
        now: datetime,
    ) -> None:
        """记下"探过了"和结果。`last_message_at=None` 表示确定从没聊过。"""

    @abstractmethod
    def mark_probe_failed(self, username: str, *, error: str) -> None:
        """记下探测失败。**不写 probed_at** —— 失败不是结论，下轮要重试。"""

    @abstractmethod
    def count(self) -> int:
        """底册里有多少人。"""
