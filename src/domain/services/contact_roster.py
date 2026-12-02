# src/domain/services/contact_roster.py
"""底册的规矩：谁进得来，谁值得建关系卡。

两条，都是死特征或一条明摆着的线，不用猜、不用拟合：

1. **进底册的必须是个真人**。公众号（`gh_`）、微信自带的系统会话（服务通知、
   文件传输助手…）、以及**群聊** —— 一组人不是一个联系人，关系卡一张卡对一个人。
   判定复用 `session_scope.non_person_reason`，只有一份答案。

2. **只给"最近有联系"的人建卡**。实测这份通讯录 2825 人，绝大多数一辈子没跟我说过
   话（群友、扫码加的、快递、办卡留的号）。全建既做不完，也没有意义 ——
   关系卡是拿来**回消息**的，几年没说过话的人要它干嘛。

第 2 条的阈值是个产品判断，所以做成显式常量摆在最上面，能一眼看见、随时改。
它不是推演出来的：改成 30 就是 30，没有别的数跟着动。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from src.domain.entities.known_contact import KnownContact
from src.domain.services.session_scope import GROUP_SUFFIX, non_person_reason

DEFAULT_RECENT_DAYS = 90     # 多少天内有联系，就算"最近有联系"、值得建卡


def roster_reason(username: str) -> str | None:
    """这个 username 该不该进底册；不该进就返回原因，该进返回 None。

    判不出来的（名字奇怪但确实是人）一律**放行** —— 和 `session_scope` 一个口径：
    宁可多记一个人，也不要静默丢掉一个真人。
    """
    if username.endswith(GROUP_SUFFIX):
        return "群聊（一张卡对应一个人，群不建关系卡）"
    return non_person_reason(username)


def recent_since(now: datetime, days: int = DEFAULT_RECENT_DAYS) -> datetime:
    return now - timedelta(days=days)


def is_recent(
    contact: KnownContact,
    *,
    now: datetime,
    days: int = DEFAULT_RECENT_DAYS,
) -> bool:
    """最近有联系 —— 只看最后一条消息的时间，没有别的条件。

    还没探过的人（`last_message_at` 是空的）**不算**最近：不知道就别猜，
    等探测跑完再说。探过而确实没聊过的，也不在名单里。
    """
    return contact.last_message_on_or_after(recent_since(now, days))


def partition_recent(
    contacts: Iterable[KnownContact],
    *,
    now: datetime,
    days: int = DEFAULT_RECENT_DAYS,
) -> tuple[list[KnownContact], list[KnownContact]]:
    """拆成（最近有联系的, 其余）。其余的也要交出去 —— 名单要能一眼核对。"""
    recent: list[KnownContact] = []
    rest: list[KnownContact] = []
    for contact in contacts:
        (recent if is_recent(contact, now=now, days=days) else rest).append(contact)
    return recent, rest


def sort_by_recency(contacts: Sequence[KnownContact]) -> list[KnownContact]:
    """最近聊过的排前面 —— 建卡按这个顺序来，先建最要紧的。

    没时间的人（还没探过）一律垫底：他们不该插在最要紧的人前面。
    """
    def key(contact: KnownContact) -> tuple[int, float]:
        moment = contact.last_message_at
        return (1, 0.0) if moment is None else (0, -moment.timestamp())

    return sorted(contacts, key=key)


__all__ = [
    "DEFAULT_RECENT_DAYS",
    "is_recent",
    "partition_recent",
    "recent_since",
    "roster_reason",
    "sort_by_recency",
]
