# src/domain/entities/travel_session.py
"""一次行程的短期状态 —— 槽位 + 最近几轮 + 当前那一版行程。

**它跟 `agent_session`（人机确认的"待答问题"）不是一回事**：那张表是"问了一句、
等他答"的一问一答，答完就覆盖；这张表是一趟行程从头改到尾的底稿，要活 72 小时。
混成一张表的话，"问了没答"和"这趟定了什么"会互相冲掉。

三层别混（plan §6.5）：长期事实在 `profile_fact` + 向量库；旅游偏好在
`TravelBrief`；**这里只放"这一趟"**（槽位、最近几轮、上一版行程）。

槽位和对话原文分开存，各自有纪律：

- **槽位是代码抽的**（`domain/services/travel_slots.py`），摘要/模型都不许改它 ——
  一次压缩能把「三天」写成「五天」，那就再也对不上了；
- **最近几轮是原文**，给模型看"他到底怎么说的"（"不想爬山"这种进不了槽位的否决项
  只能靠它）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# 一趟行程最多留几轮原文。超过就丢最早的（**并在流水里标一条**，别让人以为
# 模型"应该记得"那些 —— plan §6.5 的降级路径：摘要器还没做）。
MAX_TURNS = 6
# 空闲多久算这趟不聊了（你定的 72 小时）。按"最后一次动它"的时间算。
TTL_HOURS = 72


@dataclass(frozen=True)
class TravelSlots:
    """这趟行程已经定下来的几件事。空串 = 没说（**不是"没有"**）。"""

    destination: str = ""
    origin: str = ""
    when: str = ""
    days: int = 0
    budget: str = ""
    constraints: tuple[str, ...] = ()

    def merged(self, other: "TravelSlots") -> "TravelSlots":
        """新的盖旧的：这句说了就换，没说就留着上一句的。

        `constraints` 是**累加**（「不想爬山」之后又说「带我妈」，两条都算）；
        其余都是单值，说新的就覆盖。
        """
        return TravelSlots(
            destination=other.destination or self.destination,
            origin=other.origin or self.origin,
            when=other.when or self.when,
            days=other.days or self.days,
            budget=other.budget or self.budget,
            constraints=tuple(dict.fromkeys((*self.constraints, *other.constraints))),
        )

    def summary(self) -> str:
        """一行字：给主 Agent 和 prompt 看的（**不列空槽位**）。"""
        parts: list[str] = []
        if self.destination:
            parts.append(f"目的地{self.destination}")
        if self.origin:
            parts.append(f"从{self.origin}出发")
        if self.when:
            parts.append(self.when)
        if self.days:
            parts.append(f"{self.days} 天")
        if self.budget:
            parts.append(self.budget)
        parts.extend(self.constraints)
        return "、".join(parts)


@dataclass(frozen=True)
class TravelSession:
    """一个会话里**正在进行**的那一趟行程。"""

    chat_id: str
    contact: str = ""
    slots: TravelSlots = field(default_factory=TravelSlots)
    # 每轮一句：`我：…` / `行程：…`。给模型看原话，**不代替槽位**
    turns: tuple[str, ...] = ()
    # 上一版行程（`render_travel_plan_chat` 那段字）。下一轮改它，不从头排
    plan_text: str = ""
    status: str = "collecting"      # collecting | planned
    updated_at: datetime | None = None
    expires_at: datetime | None = None

    def alive(self, now: datetime) -> bool:
        return self.expires_at is None or self.expires_at > now

    def recent(self, limit: int = MAX_TURNS) -> tuple[str, ...]:
        # `limit<=0` 当 1：`turns[-0:]` 是整张表，不是"不取"
        return self.turns[-max(1, limit):]


__all__ = ["MAX_TURNS", "TTL_HOURS", "TravelSession", "TravelSlots"]
