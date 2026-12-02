# src/interfaces/stacks/reply.py
"""回复建议的组合根 —— 把仓储、wechat-cli、模型客户端、用例装到一起。

跟别的栈文件一样，这里是唯一允许 new 具体实现的地方。命令行（`reply_cli`）
和以后的企业微信入口都从这里拿同一个 `ReplySuggestionUseCase` —— 换入口就是换个
传话筒，中间那段是同一份代码。

用哪个模型：跟渲染画像同一个（`llm.model_for("compose")`）。理由是它要会写中文，
而且写回复跟写画像卡是同一类活儿。**将来要分开也容易** —— 在这个文件里换个
model 参数就行，用例那边一行不用动。

**记忆检索这一格是可插拔的**（`config.embedding_ready`）：

    配了嵌入  -> SqliteVecStore + 百炼嵌入 -> 按当前这句话捞 top-k（`MemoryRecallUseCase`）
    没配      -> 什么都不建 -> 记忆按时间全塞（老路子，一分钱不花）

没配不是错、也不拦着用：这个工具本来就该"没有 key 也能跑完整条链"。所以这里
（而不是用例里）判一次，**没 key 就根本不构造那两个东西** —— 用例拿到 None
就自然走全塞，不会有一次假装成功的空调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.memory_recall import MemoryRecallUseCase
from src.application.use_cases.message_sync import MessageSyncUseCase
from src.application.use_cases.reply_eval import DEFAULT_HISTORY, ReplyEvalUseCase
from src.application.use_cases.reply_suggestion import ReplySuggestionUseCase
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.domain.entities.chat_session import ChatSession
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.adapters.llm.reply_advisor import LlmReplyAdvisor
from src.infrastructure.adapters.llm.reply_judge import LlmReplyJudge
from src.infrastructure.adapters.wechat_cli.wechat_cli_adapter import WeChatCliAdapter
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository
from src.infrastructure.rag.embedding.dashscope_embedding import DashScopeEmbedding
from src.infrastructure.rag.vector_store.sqlite_vec_store import SqliteVecStore

# job_run.kind 的名字在 `application/use_cases/run_record.py`（入口共用的字符串）。


@dataclass
class ReplyStack:
    """装配好的一整套依赖。用完记得 close()。"""

    config: AppConfig
    # 会话与消息本地 SQLite —— `resync_session` 要按会话重拉
    messages: SqliteMessageRepository
    # 消息同步用例 —— 同上，两个入口共用这一份实现
    sync: MessageSyncUseCase
    # 联系人查询用例 —— 评测（`build_reply_eval`）要拿它单独回放
    query: ContactQueryUseCase
    reply: ReplySuggestionUseCase
    # 命令行收尾要打 token/耗时（`render_usage`）
    client: OpenAiCompatibleLlmClient
    # 调用账 —— 评测的裁判要接着记同一本账
    call_log: SqliteCallLog | None = field(default=None, repr=False)
    # 这一轮的流水
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    # **`profiles` / `embedding` / `store` 不单独露出来**：它们只用来装配
    # `query` 和 `reply`（检索那一格在用例里），外部没有任何人读。露在栈上就是
    # 同一份引用挂两处，还得跟着改。谁建的谁来关，清单在 `_owned`。
    # **只关自己建的**：传进来的仓储/账本归调用方管（2026-11-02，同 `MemoryStack`）。
    # `None` = 手工装的整份都归它（老测试直接 new 的那种）。
    _owned: tuple | None = field(default=None, repr=False)

    def close(self) -> None:
        if self._owned is not None:
            for item in self._owned:
                item.close()
            return
        for item in (self.messages, self.call_log, self.run_log):
            if item is not None:
                item.close()

    def __enter__(self) -> "ReplyStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_reply_stack(
    db_path: str | Path | None = None,
    *,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | Path | None = None,
    messages: SqliteMessageRepository | None = None,
    profiles: SqliteProfileRepository | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    call_log: SqliteCallLog | None = None,
) -> ReplyStack:
    """装好一整套依赖。传了仓储/客户端就用外部的（调用方负责 close）。"""
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    message_repo = messages or SqliteMessageRepository(db)
    profile_repo = profiles or SqliteProfileRepository(db)
    # 记账（后台管理要看的每次调用流水）。传了客户端就用外部的 —— 不替它记账，
    # 免得两个地方各记一份。
    ledger = call_log if call_log is not None else (None if client else SqliteCallLog(db))
    # 这一轮的流水（"问了谁、给了几条候选" / "20 道题猜中几道"）。跟调用账一个库：
    # 后台管理要按时间把它们摆在一起看，分家就得两边对时间戳。
    runs = SqliteJobRunLog(db)
    llm = client or build_llm_client(
        config, config.llm.model_for("compose"), call_log=ledger
    )
    gateway = WeChatCliAdapter(executable=executable, account=account)
    query = ContactQueryUseCase(messages=message_repo, profiles=profile_repo)

    # 记忆检索：只在配了嵌入钥匙时才装。**键名跟大模型那格是两回事** ——
    # 想停掉检索、退回全塞，把 config.toml 里 [embedding] 的 api_key 清空就行，
    # 不用改代码，也不用管大模型那边。
    embedding = store = None
    if config.embedding_ready:
        embedding = DashScopeEmbedding(
            api_key=config.embedding.api_key,
            base_url=config.embedding.base_url,
            model=config.embedding.model,
            dimension=config.embedding.dimension,
            timeout=config.embedding.timeout,
            batch_size=config.embedding.batch_size,
            # 嵌入也记账（2026-10-22 加）：不记的话后台只看得到大模型那一次调用，
            # 而"按这句话检索"每问一次就要嵌一次，钱是花了的。
            # purpose 是**公共用途**（不带人名）—— 见 CONTACT_SENTINELS
            call_log=ledger,
            purpose="embed:memory",
            log_payload=config.llm.log_payload,
        )
        store = SqliteVecStore(db, dimension=config.embedding.dimension)

    recall = (
        MemoryRecallUseCase(embedding=embedding, store=store, facts=profile_repo)
        if embedding is not None and store is not None
        else None
    )

    return ReplyStack(
        config=config,
        messages=message_repo,
        sync=MessageSyncUseCase(gateway=gateway, repo=message_repo),
        query=query,
        reply=ReplySuggestionUseCase(
            query=query, advisor=LlmReplyAdvisor(llm), recall=recall
        ),
        client=llm,
        call_log=ledger,
        run_log=runs,
        # 自己建的才归它关（传进来的归调用方）。`embedding` 不用关（它没有连接），
        # `store` / 仓储 / 账本都得关。
        _owned=tuple(
            [runs]
            + ([message_repo] if messages is None else [])
            + ([profile_repo] if profiles is None else [])
            + ([ledger] if call_log is None and ledger is not None else [])
            + ([store] if store is not None else [])
        ),
    )


def resync_session(stack: ReplyStack, session: ChatSession, window: int) -> str:
    """回答前把这个会话重拉一遍，返回**一句给人看的话**（没什么可说就返回空串）。

    不重拉就会拿着几天前的话回答"我该怎么回"，说出来的可能是对方早就翻篇了的 ——
    所以两个入口（命令行、企业微信）都要这一步，也就**只能有一份实现**。

    **要会话对象，不要 id**：调用方认人时已经拿到了，传 id 只会再查一次库。

    **拉失败不抛**：本地已有的照样能答，但必须让用户知道这次答的是旧账 ——
    于是返回"话"而不是抛异常，两个入口再各自决定怎么说（命令行打到 stderr，
    企业微信发成一个气泡）。
    """
    try:
        synced = stack.sync.sync_session(session, limit=window or 200, full=window > 0)
    except WeChatGatewayError as e:
        return f"[!] 拉新消息失败，用本地已有记录继续（可能不是最新的）：{e}"
    return f"[同步] 拉取 {synced.fetched} 条，新增 {synced.saved} 条"


# ---------------------------------------------------------------- 评测

@dataclass
class ReplyEvalStack:
    """评测用的一套：回复链 + 裁判。

    **裁判单独一个客户端**（哪怕跟写候选的是同一个模型）：这样"评测自己花了多少"
    能和"答题花了多少"分开记账。混成一份，就永远说不清评测的成本占比了。
    """

    config: AppConfig
    reply: ReplyStack
    eval: ReplyEvalUseCase
    judge_client: OpenAiCompatibleLlmClient

    @property
    def clients(self) -> tuple[OpenAiCompatibleLlmClient, ...]:
        return (self.reply.client, self.judge_client)

    def close(self) -> None:
        self.reply.close()

    def __enter__(self) -> "ReplyEvalStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_reply_eval(
    db_path: str | Path | None = None,
    *,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | Path | None = None,
    messages: SqliteMessageRepository | None = None,
    profiles: SqliteProfileRepository | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    judge_client: OpenAiCompatibleLlmClient | None = None,
    history: int = DEFAULT_HISTORY,
) -> ReplyEvalStack:
    """装好评测那一套。**不联网**：评测量的是本地历史，样本和答案都在库里。"""
    reply = build_reply_stack(
        db_path, account=account, executable=executable, config_path=config_path,
        messages=messages, profiles=profiles, client=client,
    )
    # 裁判用哪一档模型：默认跟写候选同一个（`compose`）。**两档可以不一样** ——
    # 想用更聪明的模型判、便宜的模型答，或者反过来（判断偏松/偏严是另一回事），
    # 换 model_for 的入参就行，用例那边一行不用动。
    judge_llm = judge_client or build_llm_client(
        reply.config, reply.config.llm.model_for("compose"), call_log=reply.call_log
    )
    judge = LlmReplyJudge(judge_llm)
    return ReplyEvalStack(
        config=reply.config,
        reply=reply,
        eval=ReplyEvalUseCase(
            query=reply.query, suggestion=reply.reply, judge=judge, history=history
        ),
        judge_client=judge_llm,
    )
