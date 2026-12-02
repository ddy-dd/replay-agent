# src/application/use_cases/contact_book.py
"""联系人底册 —— 先弄清"我认识谁"，再决定给谁建画像。

**为什么要这一步**：微信的通讯录有 2825 人，绝大多数一辈子没跟我说过话。
如果拿会话列表当起点，新加的联系人会在里面凭空冒出来、跟老联系人分不清；
如果拿通讯录当起点不加筛选，就得给 2825 个没聊过天的人建关系卡。

所以分三步，每步只干一件事：

    1. contacts（一次调用，免费的）  → 底册：有哪些人、叫什么
                                       没见过的 username = 我新加的联系人
    2. 探测（逐个 history --limit 1）→ 每个人最后一条消息是几点的
                                       首次两千多人跑几分钟，**探一个存一个**，可中断续跑
    3. recent()                      → 「最近有联系」的那批人才值得建关系卡

第 2 步的两种"查不到"是分开的，这是这个模块最要紧的纪律：
**查失败 != 没聊过**。失败的人 `probed_at` 不写，下轮自动重试；
被误记成"没聊过"的人会永久地不进画像名单，而且看不出来。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime

from src.application.dtos.contact_book_result import ProbeEvent, RosterRefreshResult
from src.application.ports.wechat_gateway import WeChatGateway, WeChatGatewayError
from src.domain.entities.known_contact import KnownContact
from src.domain.repositories.contact_book_repo import (
    ContactBookRepository,
    ProbeSummary,
)
from src.domain.services.contact_roster import (
    DEFAULT_RECENT_DAYS,
    partition_recent,
    roster_reason,
    sort_by_recency,
)

DEFAULT_CONTACT_LIMIT = 0        # 0 = 一次要全（实测 2825 条约 0.5 秒）


class ContactBookUseCase:
    """照看"我认识谁"这本账。"""

    def __init__(
        self,
        *,
        gateway: WeChatGateway,
        book: ContactBookRepository,
        recent_days: int = DEFAULT_RECENT_DAYS,
    ) -> None:
        self._gateway = gateway
        self._book = book
        self._recent_days = recent_days

    @property
    def recent_days(self) -> int:
        return self._recent_days

    # ---- 1. 照快照 ----

    def refresh(
        self,
        *,
        limit: int = DEFAULT_CONTACT_LIMIT,
        now: datetime | None = None,
    ) -> RosterRefreshResult:
        """拉一遍通讯录，过筛，入册。返回**这次新进来的人**。

        通讯录刷新的代价跟"有多少人"无关 —— 一次调用拿全，所以每轮都刷得起。
        这也是它跟探测（贵，实测一人一次子进程）分开的原因：这一步天天做，
        探测只在还没探过的人身上做。
        """
        now = now or datetime.now()
        contacts = self._gateway.fetch_contacts(limit=limit)

        kept: list[KnownContact] = []
        skipped: list[tuple[str, str]] = []
        for contact in contacts:
            reason = roster_reason(contact.username)
            if reason is None:
                kept.append(contact)
            else:
                skipped.append((contact.display_name, reason))

        update = self._book.observe(kept, now=now)
        return RosterRefreshResult(update=update, skipped=tuple(skipped))

    # ---- 2. 探最后一条消息的时间 ----

    def probe_pending(
        self,
        *,
        limit: int = 0,
        now: datetime | None = None,
        progress: Callable[[ProbeEvent], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ProbeSummary:
        """把还没探过的人逐个探一遍。

        `limit` 是**这一轮最多探几个**（留个上限，免得首次一跑就收不了尾）。
        探过的不会再进来，所以分几次跑和一次跑完等价。

        `should_stop` 是给 Ctrl-C 之外的"到点了先收工"用的：探测是按人存的，
        停在哪里都安全，下次接着来。
        """
        now = now or datetime.now()
        pending = self._book.pending_probe(limit=limit)
        total = len(pending)

        found: list[KnownContact] = []
        empty: list[KnownContact] = []
        failed: list[tuple[KnownContact, str]] = []

        for index, contact in enumerate(pending, start=1):
            if should_stop is not None and should_stop():
                break
            try:
                last = self._gateway.fetch_last_message_time(contact)
            except WeChatGatewayError as e:
                # 查不了 != 没聊过。只记原因，**不写 probed_at**，下轮重试。
                message = str(e).strip() or e.__class__.__name__
                self._book.mark_probe_failed(contact.username, error=message)
                failed.append((contact, message))
                event = ProbeEvent(
                    index=index, total=total, contact=contact, error=message
                )
            else:
                self._book.mark_probed(contact.username, last_message_at=last, now=now)
                probed = replace(
                    contact, last_message_at=last, probed_at=now, probe_error=""
                )
                (found if last is not None else empty).append(probed)
                event = ProbeEvent(
                    index=index, total=total, contact=contact, last_message_at=last
                )
            if progress is not None:
                progress(event)

        return ProbeSummary(
            attempted=len(found) + len(empty) + len(failed),
            found=tuple(found),
            empty=tuple(empty),
            failed=tuple(failed),
        )

    # ---- 3. 谁值得建卡 ----

    def recent(self, *, now: datetime | None = None) -> list[KnownContact]:
        """「最近有联系」的名单，最近聊过的排前面。建关系卡就按这个顺序来。"""
        now = now or datetime.now()
        recent, _ = partition_recent(
            self._book.list_all(), now=now, days=self._recent_days
        )
        return sort_by_recency(recent)

    def partition(self, *, now: datetime | None = None) -> tuple[list[KnownContact], list[KnownContact]]:
        """（最近有联系的, 其余）。其余的也交出去 —— 名单要能一眼核对。"""
        now = now or datetime.now()
        return partition_recent(self._book.list_all(), now=now, days=self._recent_days)

    # ---- 读 ----

    def total(self) -> int:
        return self._book.count()

    def pending_count(self) -> int:
        return len(self._book.pending_probe())

    def find(self, username: str) -> KnownContact | None:
        return self._book.get(username)

    def all(self) -> Sequence[KnownContact]:
        return self._book.list_all()
