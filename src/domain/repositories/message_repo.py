# src/domain/repositories/message_repo.py
"""消息仓储接口 —— 领域层只声明「要什么」，不关心数据存在哪里。

实现见 infrastructure/persistence/message_repo_impl.py（SQLite）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime

from src.domain.entities.chat_message import ChatMessage
from src.domain.entities.chat_session import ChatSession, SessionRef


class MessageRepository(ABC):
    """会话（ChatSession）与消息（ChatMessage）的持久化端口。"""

    # ---- 会话 ----

    @abstractmethod
    def save_sessions(self, sessions: Sequence[ChatSession]) -> int:
        """按 session_id 新增或更新会话，返回写入行数。"""

    @abstractmethod
    def list_sessions(self, limit: int = 20, only_unread: bool = False) -> list[ChatSession]:
        """按最新消息时间倒序返回本地已同步的会话。"""

    @abstractmethod
    def list_session_refs(self, limit: int = 20) -> list[SessionRef]:
        """按最新消息时间倒序返回会话的轻量投影（认人用，不带预览正文）。"""

    @abstractmethod
    def get_session(self, session_id: str) -> ChatSession | None:
        """取单个会话，不存在返回 None。"""

    @abstractmethod
    def delete_sessions(self, session_ids: Sequence[str]) -> int:
        """连会话带消息一起删掉，返回删掉的会话数。

        消息本来就能从微信重新拉到，所以这不是破坏性操作 —— 是"这些不该在这"。
        """

    # ---- 消息 ----

    @abstractmethod
    def save_messages(self, session: ChatSession, messages: Sequence[ChatMessage]) -> int:
        """批量写入消息，按 message_id 去重，返回【新增】条数。

        同时把 session 的元信息 upsert 一次，保证消息一定挂在已知会话下。
        """

    @abstractmethod
    def list_messages(
        self,
        session_id: str,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChatMessage]:
        """按时间正序返回某会话的消息（since/until 为闭区间）。"""

    @abstractmethod
    def messages_by_ids(self, message_ids: Sequence[str]) -> list[ChatMessage]:
        """**按 id 把这几条消息取出来**（取不到的跳过，不猜）。

        **不是按关键词搜**（那种做法 2026-10-23 删了：满库撞词捞回来一堆废话）：
        这条路的 id 是**有出处的** —— 抽取事实时记下的那几条消息
        （`profile_fact.evidence_ids` / `quote_ids`），所以取回来的是"这条结论
        对应的聊天原文"。
        """

    @abstractmethod
    def latest_message_time(self, session_id: str) -> datetime | None:
        """该会话本地最新一条消息的时间，用作增量同步的水位线。"""

    @abstractmethod
    def count_messages(self, session_id: str | None = None) -> int:
        """消息总数；传 session_id 则只统计该会话。"""
