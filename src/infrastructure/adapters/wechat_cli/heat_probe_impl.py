# src/infrastructure/adapters/wechat_cli/heat_probe_impl.py
"""用 wechat-cli 实现热度探测 —— 按天量某个会话聊了多少。

**为什么翻页而不是用 --start-time**：翻页是实测过的（10611 条三次调用拿全），
一次到位。翻到越过 `since` 就停 —— 对冷门会话是几页就够。
（后来也验证过 `--start-time` + `--offset` 能组合，见 message_sync 的说明；
这里保持翻页是因为"翻到越过起点就停"需要自己数页，用 offset 反而绕。）

**只搬"量"，不搬消息**：热度只关心每天多少条、多少字。把几万条消息读进内存
没有任何必要，边上边累加边上丢。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time

from src.application.ports.heat_probe import HeatProbe  # noqa: F401  (端口契约在这)
from src.application.ports.wechat_gateway import WeChatGateway
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.contact_heat import DailyHeat

PAGE_SIZE = 2000        # 单次翻页条数：实测 5000 也行，2000 更稳
MAX_PAGES = 40          # 兜底：再热的人也不用翻 8 万条去算一个月热度


@dataclass
class WeChatCliHeatProbe:
    gateway: WeChatGateway
    page_size: int = PAGE_SIZE
    max_pages: int = MAX_PAGES
    _cache: dict[tuple[str, date, date], tuple[DailyHeat, ...]] = field(
        default_factory=dict, repr=False
    )
    _pages: dict[tuple[str, date, date], int] = field(default_factory=dict, repr=False)

    def measure(self, session: ChatSession, *, since: date, until: date) -> tuple[DailyHeat, ...]:
        key = (session.session_id, since, until)
        if key in self._cache:
            return self._cache[key]

        since_dt = datetime.combine(since, time.min)
        until_dt = datetime.combine(until, time.max)
        buckets: dict[date, list[int]] = {}

        for page_index in range(self.max_pages):
            page = self.gateway.fetch_history(
                session, limit=self.page_size, offset=page_index * self.page_size
            )
            pages = page_index + 1
            if not page.messages:
                break

            reached_past = False
            for message in page.messages:
                stamp = message.timestamp
                if stamp < since_dt:
                    reached_past = True          # 结果是最新在前，越过起点就能停
                    continue
                if stamp > until_dt:
                    continue                     # 窗口之后的消息不算
                cell = buckets.setdefault(stamp.date(), [0, 0])
                cell[0] += 1
                cell[1] += len(message.content or "")

            if reached_past or len(page.messages) < self.page_size:
                break
        else:
            pages = self.max_pages

        result = tuple(
            DailyHeat(day=day, messages=cell[0], chars=cell[1])
            for day, cell in sorted(buckets.items())
        )
        self._cache[key] = result
        self._pages[key] = pages
        return result

    def pages_needed(self, session: ChatSession, *, since: date, until: date) -> int:
        """上一次探测这个窗口翻了几页 —— 打出来，好知道代价有多大。"""
        return self._pages.get((session.session_id, since, until), 0)
