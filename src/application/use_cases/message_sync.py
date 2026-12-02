# src/application/use_cases/message_sync.py
"""拉取会话内容 —— 从 wechat-cli 同步会话列表与聊天消息到本地仓储。

流程：sessions（拿会话）-> 逐个会话 history（拿消息）-> 去重落库。

**这里只发一次请求，不翻页。** 这是量出来的结论，不是省事：

    老做法（limit=200, offset=0）  水位线之后 4,819 条 → 只拿到 200 条，丢 4,619
    offset 翻页（limit=200 翻到底） 4,819 条 → 库里少 37 条
    offset 翻页（limit=500）        4,819 条 → 少 16 条
    offset 翻页（limit=2000）       4,819 条 → 少 2 条
    一次 limit=20000                10,611 条 → 一条不差（0.4 秒）

**但这 37/16/2 条不是 wechat-cli 丢的**（曾经这么写过，是错的）。绕开适配器直接
问 CLI：200 一页拼完 vs 一次要 2 万，10,611 行完全一致，一条不多一条不少 ——
`--limit/--offset` 翻页本身是干净的。

真正的原因在我们自己这边：`output_parser.make_message_id` 对"同一分钟、同一发送人、
同样正文"的重复消息，用 **seq = 本次请求里的第几次出现**去区分。同一组重复消息被页
边界从中间切开时，两页都把它各自的第一条编成 seq=0 —— 同一个 id，`INSERT OR IGNORE`
就把后半条吞了。页越小切开的组越多，37/16/2/0 的形状正是这么来的。

所以不翻页的理由不是"CLI 会丢"，而是：**一次拿全，每条重复消息在整个结果里只被数
一次，编号才是稳定的。** 顺带它也更快 —— 一次性拿完 10,611 条只要 0.4 秒，翻 53 页
反而慢。（一开始只拿一页、然后就把水位线推到最新，那个是真的丢数据，已经修了。）

因此 `DEFAULT_MESSAGE_LIMIT` 是**一次要多少条**，不是页大小；`--offset` 一律不用。

光有增量还不够：首次同步会把水位线钉在最新一条上，更早的记录**再无入口**。
补这条路的入口是 `backfill_session` —— 往过去挖，挖多深由热度决定
（`src.domain.services.sync_depth`），一次要到位。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from src.application.dtos.sync_result import (
    SessionListResult,
    SessionSyncResult,
    SyncResult,
)
from src.application.ports.wechat_gateway import WeChatGateway, WeChatGatewayError
from src.domain.entities.chat_session import ChatSession
from src.domain.repositories.message_repo import MessageRepository
from src.domain.services.session_scope import non_contact_reason, partition_contacts

DEFAULT_SESSION_LIMIT = 50        # 一次**管**多少个会话 —— 是联系人，不是原始会话
# 一次**问 wechat-cli 要多少条**原始会话。跟上面那个不是一回事：它吐回来的名单里
# 混着公众号和系统会话，我们筛完才轮到上面那个上限。
# 2026-10-16 实测这台机器：一次共 88 条，其中真人只有 35 个
# （公众号 48、系统会话 5）。所以按 50 去要的时候，筛完只剩 17 个人 ——
# 名额一半多浪费在公众号上，而那 50 条里第 11 条才轮到第二个真人。
# 这里一次要够（它总共也就百来条），筛完再截。
FETCH_SESSION_CEILING = 1000
# 一次要多少条。跟 sync_depth 的 DEFAULT_CEILING 对齐：本地最多留这么多，
# 所以一次最多也只要这么多。冷门会话要多了也没用（人家总共就几十条）。
DEFAULT_MESSAGE_LIMIT = 20_000
# 回答前把这个会话重拉多少条（`resync_session` 的默认窗口）。不重拉就会拿着几天前
# 的库回答"我该怎么回"，说出来的可能是对方早就翻篇了的话。**0 = 只增量拉新的。**
# 入口的 argparse 默认值也用它 —— 放这一层，入口和 job 都只往下依赖。
DEFAULT_RESYNC_WINDOW = 200


class MessageSyncUseCase:
    """会话与消息同步用例。"""

    def __init__(self, gateway: WeChatGateway, repo: MessageRepository) -> None:
        self._gateway = gateway
        self._repo = repo

    # ---- 会话 ----

    def sync_sessions(
        self, limit: int = DEFAULT_SESSION_LIMIT, only_unread: bool = False
    ) -> SessionListResult:
        """拉取最近会话并落库，返回本次拉到的**联系人**会话。

        公众号（`gh_` 开头）、文件传输助手这类非真人会话在这里就被挡住，**不落库**：
        它们只有单向推送，进来了既白花分析的钱，又污染"我自己的画像" ——
        文件传输助手那几十条也是"我发的消息"，会被数进平均句长和口头禅里。

        挡掉了谁、为什么，在返回值的 skipped 里，不静默丢。

        `limit` 是"这次**管**几个联系人"，不是"问 wechat-cli 要几条"：后者一次
        要够（`FETCH_SESSION_CEILING`），筛掉不是人的，**筛完再截**。反过来的话，
        公众号会占掉名额 —— 实测按 50 去要，筛完只剩 17 个人。见上面那段实测。

        **落库的是筛出来的所有联系人**（一行会话记录不花钱，而且"我认识谁"本来就
        该是完整的）；`limit` 只决定这轮**去拉谁的消息**。
        """
        sessions = self._gateway.fetch_sessions(limit=FETCH_SESSION_CEILING)
        if only_unread:
            sessions = [s for s in sessions if s.unread_count > 0]
        contacts, skipped = partition_contacts(sessions)
        self._repo.save_sessions(contacts)
        return SessionListResult(
            sessions=tuple(contacts[:limit]),
            skipped=tuple((_label(s), reason) for s, reason in skipped),
        )

    # ---- 单个会话的消息 ----

    def sync_session(
        self,
        session: ChatSession,
        limit: int = DEFAULT_MESSAGE_LIMIT,
        full: bool = False,
        since: datetime | None = None,
    ) -> SessionSyncResult:
        """同步一个会话的消息，**一次请求要够**。

        full=True —— 不管水位线，要最新 limit 条
        否则       —— 从水位线之后要（水位线取 since 或本地最新消息时间）

        limit 是"一次要多少条"，不是页大小：请求一次就完事，绝不翻页。
        offset 一个都不用 —— 翻页会把同一组重复消息拆到两页、编出同一个 id，
        去重时被吞掉。原因和实测数据见模块文档。
        """
        start_time = None if full else (
            since or self._repo.latest_message_time(session.session_id)
        )
        return self._fetch_once(session, limit=limit, start_time=start_time)

    def _fetch_once(
        self,
        session: ChatSession,
        *,
        limit: int,
        start_time: datetime | None,
    ) -> SessionSyncResult:
        """拉一次，落库，如实报告（含"要的条数可能不够"这件事）。"""
        # 非联系人会话一律不拉。挡在**最里面**是有意的：不管从哪条路进来的
        # （整轮同步、定时任务、还是手动点名），规则都只有这一份。
        reason = non_contact_reason(session)
        if reason is not None:
            return SessionSyncResult(
                session_id=session.session_id,
                display_name=session.display_name,
                is_group=session.is_group,
                fetched=0,
                saved=0,
                requests=0,
                skipped_reason=f"{reason}，不是真人会话",
            )

        page = self._gateway.fetch_history(
            session, limit=limit, offset=0, start_time=start_time
        )
        target = _retarget(session, page)
        saved = self._repo.save_messages(target, page.messages)
        return SessionSyncResult(
            session_id=target.session_id,
            display_name=target.display_name,
            is_group=target.is_group,
            fetched=page.count,
            saved=saved,
            since=start_time,
            failures=page.failures,
            unparsed=page.unparsed,
            # 要多少给多少 = 可能还有更多没要到。多要一点的成本远低于漏一条。
            truncated=page.count >= limit,
            local_total=self._repo.count_messages(target.session_id),
        )

    # ---- 往过去补（回填） ----

    def backfill_session(
        self,
        session: ChatSession,
        *,
        target: int,
        strict: bool = True,
    ) -> SessionSyncResult:
        """把本地记录往过去补到 target 条 —— 一次要 target 条就够了。

        为什么不按"差多少要多少"往回挖：要"最新的 target 条"是单次大 limit，每条重复
        消息只被数一次、编号稳定；要"第 300 条往前的 200 条"是 offset，会从中间切开
        重复组、编出重号的 id。反正 message_id 去重是白送的，多要的那些已经存过了，
        不花什么。

        拿到手不足 target 条 = 这人整个历史就这么多（`exhausted`）—— 那是**正常**
        结局不是失败，标出来免得看起来像没干成。

        为什么不能靠增量那条路：增量只往"新"的方向走，水位线一旦钉在最新一条，
        更早的消息再怎么同步也拿不到。
        """
        reason = non_contact_reason(session)
        if reason is not None:
            return SessionSyncResult(
                session_id=session.session_id,
                display_name=session.display_name,
                is_group=session.is_group,
                fetched=0,
                saved=0,
                backfill_target=target,
                skipped_reason=f"{reason}，不是真人会话",
            )

        have = self._repo.count_messages(session.session_id)
        if have >= target:
            return SessionSyncResult(
                session_id=session.session_id,
                display_name=session.display_name,
                is_group=session.is_group,
                fetched=0,
                saved=0,
                requests=0,
                backfill_target=target,
                local_total=have,
            )

        try:
            return self._fetch_once(session, limit=target, start_time=None).with_backfill(
                target
            )
        except WeChatGatewayError as e:
            if strict:
                raise
            return SessionSyncResult(
                session_id=session.session_id,
                display_name=session.display_name,
                is_group=session.is_group,
                fetched=0,
                saved=0,
                failures=(str(e),),
                backfill_target=target,
                local_total=have,
            )

    def backfill_messages(
        self,
        targets: Mapping[str, int],
        *,
        sessions: Sequence[ChatSession] | None = None,
        strict: bool = False,
    ) -> SyncResult:
        """批量回填。targets 是 {session_id: 要补到多少条}。

        目标由调用方算好传进来（热度 → 深度），用例本身不认识热度 ——
        "该留多深"是产品判断，放在 `domain.services.sync_depth` 里，
        这里只管把活干了。
        """
        if sessions is not None:
            pool = list(sessions)
        else:
            pool = list(self._repo.list_sessions(limit=1000))

        results: list[SessionSyncResult] = []
        for session in pool:
            target = targets.get(session.session_id)
            if not target:
                continue
            try:
                results.append(self.backfill_session(session, target=target))
            except WeChatGatewayError as e:
                if strict:
                    raise
                results.append(
                    SessionSyncResult(
                        session_id=session.session_id,
                        display_name=session.display_name,
                        is_group=session.is_group,
                        fetched=0,
                        saved=0,
                        failures=(str(e),),
                        backfill_target=target,
                        local_total=self._repo.count_messages(session.session_id),
                    )
                )
        return SyncResult(sessions=tuple(results))

    # ---- 整轮同步 ----

    def sync_messages(
        self,
        session_limit: int = DEFAULT_SESSION_LIMIT,
        messages_per_session: int = DEFAULT_MESSAGE_LIMIT,
        only_unread: bool = False,
        full: bool = False,
        sessions: Sequence[ChatSession] | None = None,
        strict: bool = False,
    ) -> SyncResult:
        """先同步会话列表，再逐个会话同步消息。

        messages_per_session 是**一次要多少条**（不翻页，见 sync_session）。
        默认 2 万比任何人的历史都长，实际等于"这个窗口里有多少要多少"。

        sessions 传入时跳过会话列表拉取，直接同步指定会话（例如只补某个群）。
        strict=False（默认）时单个会话失败只记为告警，不影响其它会话 ——
        微信里存在查不到消息的会话（服务号、brandsessionholder 等）。

        非联系人会话（公众号、文件传输助手…）在这里就被剔出去，压根不去拉。
        """
        if sessions is not None:
            contacts, blocked = partition_contacts(sessions)
            targets = list(contacts)
            skipped = tuple((_label(s), reason) for s, reason in blocked)
        else:
            listed = self.sync_sessions(limit=session_limit, only_unread=only_unread)
            targets = list(listed.sessions)
            skipped = listed.skipped

        results: list[SessionSyncResult] = []
        for session in targets:
            try:
                results.append(
                    self.sync_session(session, limit=messages_per_session, full=full)
                )
            except WeChatGatewayError as e:
                if strict:
                    raise
                results.append(
                    SessionSyncResult(
                        session_id=session.session_id,
                        display_name=session.display_name,
                        is_group=session.is_group,
                        fetched=0,
                        saved=0,
                        failures=(str(e),),
                    )
                )
        return SyncResult(sessions=tuple(results), skipped=skipped)

    # ---- 已有数据的清理 ----

    def prune_non_contacts(self) -> tuple[tuple[str, str], ...]:
        """把库里已经存下的非联系人会话删掉，返回删了谁。

        只对新数据生效是不够的：老库里已经躺着公众号和文件传输助手，
        而 `refresh_user` 是遍历**所有**会话数我发的消息的 —— 不清掉的话，
        文件传输助手那几十条会一直算进我的风格统计里。
        """
        blocked: list[tuple[ChatSession, str]] = []
        for session in self._repo.list_sessions(limit=1000):
            reason = non_contact_reason(session)
            if reason is not None:
                blocked.append((session, reason))
        if blocked:
            self._repo.delete_sessions([s.session_id for s, _ in blocked])
        return tuple((_label(s), reason) for s, reason in blocked)


def _label(session: ChatSession) -> str:
    return session.display_name or session.session_id


def _retarget(session: ChatSession, page) -> ChatSession:
    """以 wechat-cli 返回的 username 为准。

    调用方手里的会话对象可能过期（名称被改过、或者指向了另一个 username），
    照着旧的写会把消息挂到错的会话底下。
    """
    if page.session_id and page.session_id != session.session_id:
        return replace(
            session,
            session_id=page.session_id,
            display_name=page.display_name or session.display_name,
        )
    return session
