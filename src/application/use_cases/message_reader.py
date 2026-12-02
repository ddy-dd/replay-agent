# src/application/use_cases/message_reader.py
"""读消息的两个小工具 —— 用例之间共用的"读库"细节。

仓储接口的 list_messages 是"分页 + 正序"的，读全量得自己翻页、读末尾得自己算
偏移。这两件事每个用例都要做一遍，所以收到这里，别在用例里各写一份。
"""

from __future__ import annotations

from src.domain.entities.chat_message import ChatMessage
from src.domain.repositories.message_repo import MessageRepository

PAGE_SIZE = 1000     # 分页读的页大小：一条 SQL 别拉太多行


def read_all(repo: MessageRepository, session_id: str) -> list[ChatMessage]:
    """把某个会话在本地的消息全部读出来（时间正序）。"""
    collected: list[ChatMessage] = []
    offset = 0
    while True:
        page = repo.list_messages(session_id, limit=PAGE_SIZE, offset=offset)
        collected.extend(page)
        if len(page) < PAGE_SIZE:
            return collected
        offset += len(page)


def read_tail(repo: MessageRepository, session_id: str, limit: int) -> list[ChatMessage]:
    """读最新的 limit 条（时间正序返回）。"""
    if limit <= 0:
        return []
    total = repo.count_messages(session_id)
    return repo.list_messages(session_id, limit=limit, offset=max(0, total - limit))
