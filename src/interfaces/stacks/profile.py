# src/interfaces/stacks/profile.py
"""画像刷新的组合根 —— 把仓储、wechat-cli、模型客户端、用例装到一起。

这里也是**唯一**允许"看配置文件、new 具体实现"的地方：用例只知道端口，
换模型（DeepSeek -> 本地 ollama）、换存储都只改这个文件。

    python -m src.interfaces.cli.profile_cli refresh 妈妈   # 手动点名刷一个
    python -m src.main                                      # 定时任务：跑一轮就退出

"该刷谁"不在这里定 —— 那是底册的事（谁最近有联系）。这里只负责把指定的人
拉一遍消息、刷一遍画像。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from src.application.dtos.profile_result import (
    ContactRefreshResult,
    ProfileRefreshResult,
    UserRefreshResult,
)
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.contact_book import ContactBookUseCase
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.message_sync import (
    DEFAULT_MESSAGE_LIMIT,
    MessageSyncUseCase,
)
from src.application.use_cases.profile_refresh import (
    DEFAULT_MAX_EPISODES,
    DEFAULT_RESYNC_DAYS,
    ProfileRefreshUseCase,
)
from src.domain.entities.chat_session import ChatSession
from src.domain.services.contact_roster import DEFAULT_RECENT_DAYS
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.adapters.llm.profile_analyst import LlmProfileAnalyst
from src.infrastructure.adapters.wechat_cli.wechat_cli_adapter import WeChatCliAdapter
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.contact_book_repo_impl import (
    SqliteContactBookRepository,
)
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository

# 我的基础画像只是底色，一个月重渲一次就够了。中间事实照常每天攒，
# 到日子一次写进去 —— 天天写只会换措辞，版本历史全是噪音。
# **这个闸门现在归 weekly**（2026-11-02：daily 只抽事实，卡和我的画像都由 weekly 渲）。
USER_PROFILE_RENDER_EVERY_DAYS = 30


@dataclass
class ProfileStack:
    """装配好的一整套依赖。用完记得 close()。"""

    config: AppConfig
    messages: SqliteMessageRepository
    profiles: SqliteProfileRepository
    book: SqliteContactBookRepository
    refresh: ProfileRefreshUseCase
    query: ContactQueryUseCase
    analyst: LlmProfileAnalyst
    sync: MessageSyncUseCase
    contacts: ContactBookUseCase
    # 网关不露在栈上：它只用来装 `sync` / `contacts`，外面没人读
    clients: tuple[OpenAiCompatibleLlmClient, ...] = field(default=())
    call_log: SqliteCallLog | None = field(default=None, repr=False)
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    # **只关自己建的**：入口传进来的仓储/账本归调用方管（跟 `MemoryStack` 一个规矩）。
    # 以前无条件 close —— 两个栈共用一份仓储时，先关的那个把后来的直接弄挂。
    # `None` = 手工装的整份都归它（老测试那样直接 new 出来的），builder 会给明确清单。
    _owned: tuple | None = field(default=None, repr=False)

    def _owns(self, item) -> bool:
        return item is not None and (
            self._owned is None or any(item is owned for owned in self._owned)
        )

    def close(self) -> None:
        for item in (self.messages, self.profiles, self.book, self.call_log, self.run_log):
            if self._owns(item):
                item.close()

    def __enter__(self) -> "ProfileStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_profile_stack(
    db_path: str | Path | None = None,
    *,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | Path | None = None,
    recent_days: int = DEFAULT_RECENT_DAYS,
    messages: SqliteMessageRepository | None = None,
    profiles: SqliteProfileRepository | None = None,
    book: SqliteContactBookRepository | None = None,
    call_log: SqliteCallLog | None = None,
) -> ProfileStack:
    """装好一整套依赖。传了仓储就用外部的（调用方负责 close）。

    `recent_days` 要一路传到底册（`ContactBookUseCase`）—— "多少天内有联系算
    最近"这件事是**用例**在算的。入口（`stacks/daily.py`）自己记着这个数、只打印
    在日志里，底册那边却还是默认 90 天，就是两边各说各话：日志写 30 天、
    名单按 90 天出，而且不报错。
    """
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    message_repo = messages or SqliteMessageRepository(db)
    profile_repo = profiles or SqliteProfileRepository(db)
    book_repo = book or SqliteContactBookRepository(db)

    # 每次调用的流水账（后台管理看的就是它）。跟别的仓储同一个库文件。
    ledger = call_log if call_log is not None else SqliteCallLog(db)
    # 每一轮任务的流水。跟调用账一个库，但记的不是一回事："这一轮干了什么"
    # （刷了谁、谁被挡掉了、欠多少片段），不是"每次调用花了多少"。
    # **谁跑一轮谁自己来写**（daily / reply_cli / reply_eval_cli 各写各的 kind），
    # 这里只负责把连接装好。
    runs = SqliteJobRunLog(db)
    extract_model = config.llm.model_for("extract")
    compose_model = config.llm.model_for("compose")
    # 抽事实和渲染可以用不同模型：抽事实量大要便宜，渲染要会写中文。
    # **两个模型名一样时共用同一个客户端**，记账（calls/tokens）才不会两头分。
    # （要不要"打草稿"是全局的一个开关，不按档分 —— 所以共用得起来。）
    extractor = build_llm_client(config, extract_model, call_log=ledger)
    composer = (
        extractor if compose_model == extract_model
        else build_llm_client(config, compose_model, call_log=ledger)
    )

    analyst = LlmProfileAnalyst(extractor, composer)
    gateway = WeChatCliAdapter(executable=executable, account=account)

    # 这套栈自己建的才归它关（传进来的仓储/账本归调用方）
    owned = [runs]
    if messages is None:
        owned.append(message_repo)
    if profiles is None:
        owned.append(profile_repo)
    if book is None:
        owned.append(book_repo)
    if call_log is None:
        owned.append(ledger)

    return ProfileStack(
        config=config,
        messages=message_repo,
        profiles=profile_repo,
        book=book_repo,
        refresh=ProfileRefreshUseCase(
            messages=message_repo, profiles=profile_repo, analyst=analyst
        ),
        query=ContactQueryUseCase(messages=message_repo, profiles=profile_repo),
        analyst=analyst,
        sync=MessageSyncUseCase(gateway=gateway, repo=message_repo),
        contacts=ContactBookUseCase(
            gateway=gateway, book=book_repo, recent_days=recent_days
        ),
        clients=(extractor,) if composer is extractor else (extractor, composer),
        call_log=ledger,
        run_log=runs,
        _owned=tuple(owned),
    )


def refresh_contact_set(
    stack: ProfileStack,
    session_ids: Sequence[str],
    *,
    sync_first: bool = True,
    messages_per_session: int = DEFAULT_MESSAGE_LIMIT,
    resync_days: int = DEFAULT_RESYNC_DAYS,
    max_episodes: int = DEFAULT_MAX_EPISODES,
    render_interval_days: int = 0,
    compose: bool = True,
    now: datetime | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> ProfileRefreshResult:
    """把指定的这几个联系人拉一遍新消息、再刷画像。

    只干这一件事，不决定"该刷谁" —— 名单是调用方（底册）给的。

    `compose=False` 是 **daily 那条路**（2026-11-02 起重构）：只抽事实、不写卡，
    攒下的由 weekly 一次性渲进去。

    `render_interval_days` 原样交给用例：只有 `compose=True` 时才有意义。
    """
    now = now or datetime.now()
    # 按 session_id 记，**只贴到失败的那个人身上**。曾经是一条全局 note
    # 复制给所有联系人，日志里同一条"同步失败"重复了十几遍，反而看不出是谁。
    sync_failures: dict[str, str] = {}
    # 同步成功时也可能有话要说（要的条数一次给满了 = 可能还有更早的没拿到）。
    # 原来这些 `SessionSyncResult.warnings` 直接被丢掉 —— 报告里看着"同步没事"，
    # 实际上少拉了一段历史。跟失败分开存：失败要计数，告警只贴到人身上。
    sync_notes: dict[str, list[str]] = {}
    sync_attempted = 0

    def _note(session_id: str, text: str) -> None:
        bucket = sync_notes.setdefault(session_id, [])
        if text not in bucket:
            bucket.append(text)

    if sync_first:
        for session_id in session_ids:
            session = _session_for(stack, session_id, now)
            if session is None:
                continue
            sync_attempted += 1
            # ① 增量：水位线之后的新消息。
            try:
                synced = stack.sync.sync_session(session, limit=messages_per_session)
            except WeChatGatewayError as e:
                # 拉不到就用本地已有记录刷，别把整轮任务带崩
                sync_failures[session_id] = f"同步失败（改用本地已有记录）：{e}"
            else:
                for warning in synced.warnings:
                    _note(session_id, f"同步：{warning}")
            # ② 按时间重拉最近这几天：捞**后到的语音转写**（见 DEFAULT_RESYNC_DAYS）。
            if resync_days > 0:
                try:
                    resynced = stack.sync.sync_session(
                        session,
                        limit=messages_per_session,
                        since=now - timedelta(days=resync_days),
                    )
                except WeChatGatewayError:
                    pass          # 增量已经成功过，这一步只是补漏
                else:
                    for warning in resynced.warnings:
                        _note(session_id, f"补拉：{warning}")

    if progress is not None:
        for index, session_id in enumerate(session_ids, start=1):
            session = stack.messages.get_session(session_id)
            progress(index, len(session_ids), session.display_name if session else session_id)

    result = stack.refresh.refresh_many(
        session_ids,
        max_episodes=max_episodes,
        render_interval_days=render_interval_days,
        compose=compose,
        now=now,
    )
    # 同步失败 / 没拉全要说出来：画像照样刷了，但可能是在旧记录（或半段记录）上刷的。
    patched = []
    for item in result.results:
        notes = list(sync_notes.get(item.session_id, ()))
        failure = sync_failures.get(item.session_id)
        if failure:
            notes.insert(0, failure)
        patched.append(replace(item, warnings=item.warnings + tuple(notes)))
    return replace(
        result,
        results=tuple(patched),
        sync_attempted=sync_attempted,
        sync_failed=len(sync_failures),
    )


def compose_recent(
    stack: ProfileStack,
    *,
    days: int = 7,
    now: datetime | None = None,
    log: Callable[[str], None] = print,
) -> tuple[ContactRefreshResult, ...]:
    """把**最近 N 天更新过事实**的人各渲一张卡 —— 这就是 weekly 的第二件事。

    为什么在 weekly 不在 daily（2026-11-02 起，用户定的分工）：

        抽事实  每天做（daily，便宜）—— 一天几条结论，落 `profile_fact`
        渲卡    一周做（这里）—— 要把这一周攒下的**所有**事实读一遍、写成一张卡，
                是一次更贵的 compose 调用；天天写只会换措辞，版本历史全是噪音

    名单**从事实表来**，不看底册、也不看热度：一个人只要这周有新结论，
    卡就该跟着变（卡是回复链的依据；要不要进 RAG 是另一条规矩）。

    `extract=False`：抽事实是 daily 的活，这里一条都不碰 —— 只读已有事实。
    一个人出错不带走整轮（跟 `refresh_many` 同一个口径）。
    """
    now = now or datetime.now()
    since = now - timedelta(days=days)

    newest: dict[str, datetime] = {}
    for fact in stack.profiles.list_facts(limit=0):
        when = fact.extracted_at or fact.observed_at
        if when is None or when < since:
            continue
        if when > newest.get(fact.session_id, since - timedelta(seconds=1)):
            newest[fact.session_id] = when

    picked = sorted(newest)
    if not picked:
        log(f"[渲卡] 最近 {days} 天没人更新过事实 —— 这周不用渲")
        return ()

    log(f"[渲卡] 最近 {days} 天更新过事实的 {len(picked)} 个人，逐个写卡")
    results: list[ContactRefreshResult] = []
    for index, session_id in enumerate(picked, start=1):
        session = stack.messages.get_session(session_id)
        name = session.display_name if session is not None else session_id
        try:
            result = stack.refresh.refresh_contact(
                session_id,
                extract=False,          # 不抽事实（daily 干过了）
                compose=True,           # 只写卡
                advance_anchor=True,    # 算"定时任务那一版"，推进周节奏锚点
                now=now,
            )
        except Exception as error:  # noqa: BLE001 —— 一个人的意外不带走整轮
            log(f"[渲卡] {index}/{len(picked)} {name}：没渲成（{type(error).__name__}：{error}）")
            continue
        got = "新写了一版" if result.profile_version else "沿用上一版"
        log(f"[渲卡] {index}/{len(picked)} {name}：{got}")
        results.append(result)
    return tuple(results)


def compose_user_profile(
    stack: ProfileStack,
    *,
    every_days: int = USER_PROFILE_RENDER_EVERY_DAYS,
    now: datetime | None = None,
    log: Callable[[str], None] = print,
) -> UserRefreshResult | None:
    """渲「我的画像」—— weekly 的第三件事（2026-11-02 从 daily 搬过来）。

    返回 `None` 表示**没到日子**（一次调用都没花）；否则是这一轮的结果。

    为什么是 30 天一次，而不是像关系卡那样一周一次：关系卡跟着这个人的事实走，
    变一次就该跟着变；我的画像写的是"我是什么样的人"，那是底色，一个月取一批
    片段重写一次就够。中间 USER/RELATION 事实照常每天攒着，到日子一起读。

    锚点只认**定时任务**渲出来的那一版（`user_auto_render_anchor`）：手动
    `profile_cli refresh-user` 不推它 —— 否则手动跑几次就把下一次推到几个月后。
    没有锚点时退回上一版的时间；日期按日历日比，跟关系卡那 7 天同一个尺度。

    渲失败（超时/限流）**不推进任何东西**：`refresh_user` 自己不写空版、
    不动 `updated_at`，所以下周照样到期重试。
    """
    now = now or datetime.now()
    stored = stack.profiles.get_user_profile()
    anchor = stack.profiles.user_auto_render_anchor() or (
        stored.updated_at if stored is not None else None
    )
    due = (
        stored is None
        or anchor is None
        or (now.date() - anchor.date()).days >= every_days
    )
    if not due:
        log(
            f"[我的画像] 上一版还不满 {every_days} 天，不重渲"
            f"（沿用 v{stored.version}）"
        )
        return None

    try:
        result = stack.refresh.refresh_user(now=now, auto=True)
    except Exception as error:  # noqa: BLE001 —— 跟渲卡同口径：这一步坏了不带走整轮
        log(f"[!] 我的画像这轮没渲成：{type(error).__name__}：{error}")
        return None

    for warning in result.warnings:
        log(f"[我的画像] {warning}")
    if result.rendered:
        log(
            f"[我的画像] v{result.profile_version}"
            f"（覆盖 {result.contacts_analyzed} 个联系人）"
        )
    elif result.ok:
        log(f"[我的画像] 这轮没写出新版本，沿用 v{result.profile_version}")
    else:
        log("[我的画像] 这轮没渲成，也没有上一版可沿用（下周再试）")
    return result


def _session_for(stack: ProfileStack, session_id: str, now: datetime):
    """拿这个会话的元信息。本地还没有就从底册里现造一个。

    现造的那个只用来**发起查询**（`session_id` 就是 wxid，够了），真正的名字
    由 wechat-cli 回给我们的 `chat` 字段覆盖（见 message_sync._retarget）。
    """
    session = stack.messages.get_session(session_id)
    if session is not None:
        return session
    contact = stack.book.get(session_id)
    if contact is None:
        return None
    return ChatSession(
        session_id=session_id,
        display_name=contact.display_name,
        is_group=False,
        unread_count=0,
        last_message_preview="",
        last_message_type="",
        last_message_time=contact.last_message_at or now,
    )
