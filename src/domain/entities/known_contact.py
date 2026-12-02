# src/domain/entities/known_contact.py
"""联系人底册里的一个人 —— "我认识谁"。

**底册和画像是两件事，别混。** 画像记的是"我跟这个人是什么关系"；底册记的是
"我的通讯录里有这个人"。微信的 `contacts` 一次就把 2825 个联系人全给你，
里面绝大多数人**一辈子没跟我说过话**（群友、扫码加的、快递、办卡留的号）。
给这些人抽事实、建关系卡，既做不完也没有意义。

所以底册的唯一用途是**分清新人和老人**：第一次先照一张快照，以后哪天冒出来一个
不在底册里的 `username`，那才是**新加的联系人**（而不是"我漏同步了"）。
顺带它记着每个人最后一条消息的时间，用来回答"谁最近有联系" —— 关系卡只给这批人建。

`username`（wxid）是主键：它是微信内部的稳定 id，昵称和备注都会改，id 不会。
查询也一律用它 —— 实测 `history` 认 wxid 和备注，**不认昵称**。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class KnownContact:
    """底册里的一行。

    探测状态用两个字段表示，够了，也不会有自相矛盾的组合：

    - `probed_at` 有值 = **探过了**（哪怕探出来是"从没聊过"）。没值 = 还没探。
    - `last_message_at` 有值 = 探到的最后一条消息时间；没值 + 探过了 = 从没聊过。
    - `probe_error` 有值 = 上次探测**失败**了（网络、CLI 报错…）。
      失败**不算探过**（`probed_at` 仍是空的），所以下轮会自动重试 ——
      一次查询抖动绝不能被记成"这个人没聊过"，那就永久漏掉了。
    """

    username: str
    nick_name: str = ""
    remark: str = ""
    first_seen_at: datetime | None = None   # 第一次出现在底册里的时间
    last_seen_at: datetime | None = None    # 最近一次出现在底册里的时间

    last_message_at: datetime | None = None  # 探到的：最后一条消息的时间
    probed_at: datetime | None = None        # 探成功的时间（含"探出来是空的"）
    probe_error: str = ""                    # 上次探测失败的原因（空 = 没失败过）

    @property
    def display_name(self) -> str:
        """给人看的名字：备注优先（那是我自己起的，最认得出）。"""
        return self.remark or self.nick_name or self.username

    def last_message_on_or_after(self, moment: datetime) -> bool:
        """最后一条消息不早于某一刻 —— "最近有联系"就靠这一句。"""
        return self.last_message_at is not None and self.last_message_at >= moment


__all__ = ["KnownContact"]
