# src/domain/entities/chat_session.py
"""一个微信会话（私聊或群聊）—— 认人、取消息都从它开始。

`SessionRef` 是它的**轻量投影**：认人要扫几百个会话，只取认人用得上的那四列。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ChatSession:
    """聊天会话领域实体。"""

    session_id: str          # 会话唯一标识，映射原始 username
    display_name: str        # 会话显示名称，映射原始 chat
    is_group: bool           # 是否群聊
    unread_count: int        # 未读消息数
    last_message_preview: str  # 最新消息预览
    last_message_type: str   # 最新消息类型
    last_message_time: datetime  # 最新消息时间戳


@dataclass(frozen=True)
class SessionRef:
    """会话的**轻量投影** —— 只够认人用（名字匹配 + 撞车时排序）。

    认人要扫几百个会话，完整 `ChatSession` 还带着 `last_message_preview` 那种正文；
    这里只取 4 列。命中之后才按 `session_id` 取完整会话（最多 5 个）。
    """

    session_id: str
    display_name: str
    unread_count: int
    last_message_time: datetime | None


