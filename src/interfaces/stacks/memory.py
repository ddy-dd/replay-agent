# src/interfaces/stacks/memory.py
"""「搜记忆」那条链的组合根 —— 仓储、联系人查询、检索（可选）、模型客户端。

它比闲聊那条重：要能**在这个人的记录里查**，所以得装消息仓储、画像仓储、
向量库（配了嵌入才有）和 `MemoryRecallUseCase`。工具本身仍然复用回复链那个
`SearchMemoryTool`（工具实现是共用件）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.memory_answer import MemoryAnswerUseCase
from src.application.use_cases.memory_recall import MemoryRecallUseCase
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.adapters.llm.memory_advisor import LlmMemoryAdvisor
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository
from src.infrastructure.rag.embedding.dashscope_embedding import DashScopeEmbedding
from src.infrastructure.rag.vector_store.sqlite_vec_store import SqliteVecStore

# job_run.kind 的名字在 `application/use_cases/run_record.py`（入口共用的字符串）。


@dataclass
class MemoryStack:
    config: AppConfig
    # **仓储 / 客户端 / 检索那一格都不露在栈上**：它们只用来装配 `memory`，
    # 外部没人读（`close()` 走的是 `_owned` 清单，不看这些字段）。
    memory: MemoryAnswerUseCase
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    # **只关自己建的**：入口传进来的仓储/账本归调用方管（跟回复栈一个规矩）
    _owned: tuple = field(default=(), repr=False)

    def close(self) -> None:
        for item in reversed(self._owned):
            item.close()

    def __enter__(self) -> "MemoryStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_memory_stack(
    db_path: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    messages: SqliteMessageRepository | None = None,
    profiles: SqliteProfileRepository | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    call_log: SqliteCallLog | None = None,
) -> MemoryStack:
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    owned: list = []
    if messages is None:
        message_repo = SqliteMessageRepository(db)
        owned.append(message_repo)
    else:
        message_repo = messages
    if profiles is None:
        profile_repo = SqliteProfileRepository(db)
        owned.append(profile_repo)
    else:
        profile_repo = profiles
    if call_log is not None:
        ledger = call_log
    elif client is None:
        ledger = SqliteCallLog(db)
        owned.append(ledger)
    else:
        ledger = None
    runs = SqliteJobRunLog(db)
    owned.append(runs)
    llm = client or build_llm_client(
        config, config.llm.model_for("compose"), call_log=ledger
    )
    query = ContactQueryUseCase(messages=message_repo, profiles=profile_repo)

    embedding = store = recall = None
    if config.embedding_ready:
        embedding = DashScopeEmbedding(
            api_key=config.embedding.api_key,
            base_url=config.embedding.base_url,
            model=config.embedding.model,
            dimension=config.embedding.dimension,
            timeout=config.embedding.timeout,
            batch_size=config.embedding.batch_size,
            call_log=ledger,
            purpose="embed:memory",
            log_payload=config.llm.log_payload,
        )
        store = SqliteVecStore(db, dimension=config.embedding.dimension)
        owned.append(store)
        recall = MemoryRecallUseCase(
            embedding=embedding, store=store, facts=profile_repo
        )

    return MemoryStack(
        config=config,
        memory=MemoryAnswerUseCase(
            query=query, advisor=LlmMemoryAdvisor(llm), recall=recall
        ),
        run_log=runs,
        _owned=tuple(owned),
    )


__all__ = [
    "MemoryStack",
    "build_memory_stack",
]
