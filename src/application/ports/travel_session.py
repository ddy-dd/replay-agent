# src/application/ports/travel_session.py
"""一次行程的短期状态存在哪儿 —— **只管存取，不管过期/合并**（那是用例的事）。

为什么要落库、而不是让模型记着：子 Agent 是无状态、不能暂停的（你 2026-10-24 定
的规矩）。"这趟定了什么"必须能被下一条消息读到，而且**入口不止一个** ——
装了主 Agent 走 `travel_agent` 工具，没装走 `handle_travel` 直连，两条路得看到
同一份行程。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.domain.entities.travel_session import TravelSession


class TravelSessionStore(ABC):
    @abstractmethod
    def get(self, chat_id: str) -> TravelSession | None:
        """这个会话正在进行的那一趟；没有就是 None（**过期的也原样返回**，
        由用例按 `expires_at` 判断 —— 存储层不做业务判断）。"""

    @abstractmethod
    def save(self, session: TravelSession) -> None:
        """整条覆盖写（一个会话只有一趟活跃行程）。"""

    @abstractmethod
    def clear(self, chat_id: str) -> None:
        """这一趟不弄了 / 过期了：整条删掉。"""

    @abstractmethod
    def purge(self) -> int:
        """清掉已经过期的行，返回清了几条（这张表只增不减会变成脏表）。"""


__all__ = ["TravelSessionStore"]
