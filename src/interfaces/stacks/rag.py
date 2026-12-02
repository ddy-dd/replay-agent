# src/interfaces/stacks/rag.py
"""RAG 生命周期的组合根 —— 「谁该进、谁该缩」那一轮。

跟 `profile.py` 一样，这里是唯一允许 new 具体实现的地方。

**demo 的两个可替换件**（都用零依赖的本地实现顶着，将来换真的只动这里）：

    热度探测   WeChatCliHeatProbe     -> 已经是真的（翻页问 wechat-cli）
    嵌入       HashedNgramEmbedding   -> 占位，不懂语义
    向量库     InMemoryVectorStore    -> 占位，生产建议 sqlite-vec

**每周一轮**走 `rag_cli weekly --apply`（launchd 周一 04:00，见 `interfaces/cli/rag_cli.py`）：
同步新记录 + 算一遍热度、按判据推进状态；渲两张卡那一步在画像那一侧
（`profile.compose_recent` / `compose_user_profile`）。
`rag_cli status` 是随时手看的，不承担节奏。

**灌索引不在这儿**：那是"记下来的细节怎么找回来"（`memory_index.py`），跟这边
"谁该进 RAG"是两码事 —— 两个栈的向量库和嵌入也不是一套，这边是本地哈希占位，
那边是真嵌入（要 key）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.application.dtos.rag_result import RagStatusResult, RagWeeklyReport
from src.application.dtos.sync_result import SyncResult
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.message_sync import (
    DEFAULT_MESSAGE_LIMIT,
    DEFAULT_SESSION_LIMIT,
    MessageSyncUseCase,
)
from src.application.use_cases.rag_heat import RagHeatUseCase
from src.application.use_cases.reply_retrieval import ReplyRetrievalUseCase
from src.domain.services.rag_lifecycle import DEFAULT_SCALE
from src.infrastructure.adapters.wechat_cli.heat_probe_impl import WeChatCliHeatProbe
from src.infrastructure.adapters.wechat_cli.wechat_cli_adapter import WeChatCliAdapter
from src.infrastructure.config import DEFAULT_REGISTRY_PATH, load_config
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.rag_registry_impl import JsonRagRegistry
from src.infrastructure.rag.embedding.hash_embedding import HashedNgramEmbedding
from src.infrastructure.rag.vector_store.inmemory_vector_store import InMemoryVectorStore


@dataclass
class RagStack:
    # **只露调用方真读的那几样**：网关 / 探针 / 登记处 / 向量库 / 嵌入都只用来
    # 装配 `sync` / `heat` / `retrieval`，外面没人读 —— 不再各挂一份。
    messages: SqliteMessageRepository
    sync: MessageSyncUseCase
    heat: RagHeatUseCase
    retrieval: ReplyRetrievalUseCase
    run_log: SqliteJobRunLog | None = None
    _extra: list = field(default_factory=list, repr=False)

    def close(self) -> None:
        self.messages.close()
        if self.run_log is not None:
            self.run_log.close()

    def __enter__(self) -> "RagStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_rag_stack(
    db_path: str | Path | None = None,
    *,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | Path | None = None,
    registry_path: str | Path | None = None,
    dimension: int = 512,
    weekly_periods: int = 8,
    monthly_periods: int = 12,
) -> RagStack:
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    messages = SqliteMessageRepository(db)
    gateway = WeChatCliAdapter(executable=executable, account=account)
    probe = WeChatCliHeatProbe(gateway=gateway)
    registry = JsonRagRegistry(Path(registry_path or DEFAULT_REGISTRY_PATH))
    embedding = HashedNgramEmbedding(dimension=dimension)
    store = InMemoryVectorStore()
    # 跟 daily / 手动刷画像共用同一张 job_run：手跑的那一轮也要留下
    # "几点开始、拉了多少、谁的状态动了"，不能只活在 launchd 的日志里。
    runs = SqliteJobRunLog(db)

    return RagStack(
        messages=messages,
        sync=MessageSyncUseCase(gateway=gateway, repo=messages),
        heat=RagHeatUseCase(
            messages=messages,
            probe=probe,
            registry=registry,
            weekly_periods=weekly_periods,
            monthly_periods=monthly_periods,
        ),
        retrieval=ReplyRetrievalUseCase(embedding=embedding, store=store),
        run_log=runs,
    )


# ---------------------------------------------------------------- 每周一轮

def run_weekly_round(
    *,
    sync: MessageSyncUseCase,
    heat: RagHeatUseCase,
    session_limit: int = DEFAULT_SESSION_LIMIT,
    messages_per_session: int = DEFAULT_MESSAGE_LIMIT,
    apply: bool = False,
) -> RagWeeklyReport:
    """一周干一遍：**先把新记录拉进本地库，再算一遍热度**。

    次序是有讲究的：热度决定谁该进 RAG，而进了 RAG 的人要能被回复链路用上 ——
    那是本地库里的消息，所以同步在前。

    热度**一周算一次就够，不必按天**：判据本身就是按周的（连热四周进、连冷四周缩），
    一天算一次改变不了任何结论，却要把每个人的整段历史重新翻一遍页。

    **同步整段挂了就到此为止**：网关都不通（没登录 / `sessions` 超时），再逐个去问
    热度只会把同一个超时重复几十遍。把原因写进报告、让退出码变成 3 —— 这一轮
    照样"跑完"了，流水和日志里看得到为什么没算。热度那一步整轮性的异常同理：
    收进报告的 errors 里，不往上 traceback。
    """
    try:
        result = sync.sync_messages(
            session_limit=session_limit, messages_per_session=messages_per_session
        )
    except WeChatGatewayError as error:
        note = f"{type(error).__name__}：{error}"
        return RagWeeklyReport(
            sync=SyncResult(),
            status=RagStatusResult(rows=(), scale=DEFAULT_SCALE),
            applied=apply,
            sync_error=f"拉会话列表就失败了（热度也没算）：{note}",
        )
    try:
        status = heat.status(session_limit=session_limit, apply=apply)
    except Exception as error:  # noqa: BLE001 —— 定时任务不许 traceback 掉
        # 单个人的探测失败 `heat.status` 自己会收进 errors；能冒到这里的
        # 是整轮性的（本地库坏了、登记处写不进去）。照样把这一轮跑完：
        # 原因进报告，退出码按"一个人都没算成"报 3。
        note = f"{type(error).__name__}：{error}"
        status = RagStatusResult(
            rows=(), scale=DEFAULT_SCALE, errors=(("热度", f"整轮没算成：{note}"),)
        )
    return RagWeeklyReport(sync=result, status=status, applied=apply)


def _sync_all_failed(sync: SyncResult) -> bool:
    """去拉过的会话**每一个都失败、且一条都没拉到**。

    不能拿 `messages_fetched == 0` 当判据：水位线之后没有新消息（比如休假一周）
    也会是 0，那是成功，不是坏。也不看 `failure` 一项：一页里有几行解析不了时
    `fetched` 仍然大于 0，那些是告警、不是全灭。
    """
    attempted = [item for item in sync.sessions if not item.skipped]
    return bool(attempted) and all(
        item.fetched == 0 and item.failures for item in attempted
    )


def weekly_exit_code(report: RagWeeklyReport) -> int:
    """交给系统定时器的退出码。**输出没人盯，退出码是唯一会被看见的信号。**

        0  该拉的拉了、该算的算了（有告警、有"该动而没动"，都还算 0）
        3  同步整段没跑成、所有会话都拉失败、或一个人都没算成 —— 那头坏了
           （wechat-cli 没登录 / 账号名写错 / 挂了）

    **"这周没人说话"是 0，不是 3**：会话都拉成功了，只是水位线之后没有新消息。
    只有 0 和 3：这条链**不花钱**，没有"缺 key"那类状态可分。
    "该动而没动"是 dry run 的正常结果，不是错。
    """
    if report.sync_error:
        return 3
    if _sync_all_failed(report.sync):
        return 3
    if not report.status.rows and report.status.errors:
        return 3
    return 0


def weekly_run_detail(report: RagWeeklyReport) -> dict[str, object]:
    """每周这一轮写进 `job_run.detail_json` 的东西。

    只放**能对着日志复核的数**，不塞整张热度表（那是 `status` 的活）。
    """
    return {
        "sessions_synced": report.sync.sessions_synced,
        "messages_fetched": report.sync.messages_fetched,
        "messages_saved": report.sync.messages_saved,
        "skipped": report.sync.skipped_count,
        "checked": len(report.status.rows),
        "moved": len(report.moved),
        "applied": report.applied,
        "errors": [[name, error] for name, error in report.status.errors],
        "sync_error": report.sync_error,
    }


__all__ = [
    "RagStack",
    "build_rag_stack",
    "run_weekly_round",
    "weekly_exit_code",
    "weekly_run_detail",
]
