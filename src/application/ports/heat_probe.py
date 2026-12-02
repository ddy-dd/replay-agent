# src/application/ports/heat_probe.py
"""热度探测端口 —— 按日期窗口直接量"这段时间聊了多少"。

**为什么不复用消息仓储**：本地库每条会话只留同步窗口那么多条，对热的人是盲的。
实测 `小林` 库里 300 条连半天都盖不住 —— 拿它算周热度会得出反的结论。
所以热度必须**绕过本地库**，直接问数据源。

实现见 `infrastructure/adapters/wechat_cli/heat_probe_impl.py`。
"""

from __future__ import annotations

from datetime import date
from typing import Protocol, runtime_checkable

from src.domain.entities.chat_session import ChatSession
from src.domain.entities.contact_heat import DailyHeat


@runtime_checkable
class HeatProbe(Protocol):
    """量某个会话在 [since, until] 之间每天聊了多少。

    实现见 `infrastructure/adapters/wechat_cli/heat_probe_impl.py`（`WeChatCliHeatProbe`）。
    """

    def measure(self, session: ChatSession, *, since: date, until: date) -> tuple[DailyHeat, ...]:
        """按天返回。**没有消息的日子可以不返回** —— 缺口由领域层补空窗口。

        返回的是"这一天的量"，不是消息本身：热度只关心量级，
        把几万条消息搬进内存没有任何必要。
        """
