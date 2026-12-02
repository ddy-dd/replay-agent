# src/interfaces/stacks/memory_index.py
"""细节记忆的组合根 —— **事实进向量库**（灌）、**按话捞出来**（检索）。

跟 `rag.py` 是两码事，别混：那个管的是"谁该进 RAG"这套生命周期（热度、状态、
缩索引），这个管的是"记下来的细节怎么找回来"。两个栈的向量库和嵌入也不是一套
—— 那边是本地哈希占位，这边是真嵌入（要 key）。

准入名单（`sessions_with_facts` / `sessions_in_rag`）也在这里：灌索引的下一步
就是"该灌谁"，它跟灌的动作是同一件事的两半。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from src.application.use_cases.memory_index import MemoryIndexUseCase
from src.application.use_cases.memory_recall import MemoryRecallUseCase
from src.domain.services.rag_lifecycle import RagState
from src.infrastructure.config import DEFAULT_REGISTRY_PATH, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository
from src.infrastructure.persistence.rag_registry_impl import JsonRagRegistry
from src.infrastructure.rag.embedding.dashscope_embedding import DashScopeEmbedding
from src.infrastructure.rag.vector_store.sqlite_vec_store import SqliteVecStore


@dataclass
class MemoryIndexStack:
    """细节记忆这一格：**事实进向量库**（灌）、**按话捞出来**（检索）。"""

    messages: SqliteMessageRepository
    profiles: SqliteProfileRepository
    store: SqliteVecStore
    index: MemoryIndexUseCase
    recall: MemoryRecallUseCase
    # 嵌入的调用账（2026-10-22 加）：灌库是花钱的大头，`rag_cli ingest` 那一轮
    # 也得在后台看得见 —— 不然"这一轮花了多少"只算得到大模型那部分
    call_log: SqliteCallLog | None = field(default=None, repr=False)

    def close(self) -> None:
        self.messages.close()
        self.profiles.close()
        self.store.close()
        if self.call_log is not None:
            self.call_log.close()

    def __enter__(self) -> "MemoryIndexStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_index_stack(
    db_path: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
) -> MemoryIndexStack:
    """装好细节记忆那一套。**没配嵌入就抛 `MemoryNotConfigured`** ——
    这一格没有"退化成全塞"的说法：它全部的意义就是嵌入，缺了就该明说。

    （回复链路那边不一样：它把记忆当材料里的一格，缺了照样能出候选，所以那边
    是"没配就不装"，见 `reply.py`。）
    """
    config = load_config(config_path)
    if not config.embedding_ready:
        raise MemoryNotConfigured(
            "还没配好嵌入（api_key / base_url / model 三格都要填），灌不进去也检索不了。\n"
            "在 config.toml 里照 config.example.toml 填这段：\n"
            '  [embedding]\n  api_key = "sk-..."\n'
            '  base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"\n'
            '  model = "text-embedding-v4"\n'
            "（嵌入是另一家、另一个 key —— 大模型没有嵌入接口；想只用全塞就把这段删掉）"
        )
    db = Path(db_path or config.db_path)
    messages = SqliteMessageRepository(db)
    profiles = SqliteProfileRepository(db)
    ledger = SqliteCallLog(db)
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
    return MemoryIndexStack(
        messages=messages,
        profiles=profiles,
        store=store,
        call_log=ledger,
        index=MemoryIndexUseCase(
            facts=profiles, embedding=embedding, store=store,
            batch_size=config.embedding.batch_size,
        ),
        recall=MemoryRecallUseCase(embedding=embedding, store=store, facts=profiles),
    )


class MemoryNotConfigured(RuntimeError):
    """这一格要花钱（嵌入），没配 key 就没得商量 —— 跟"没配也能退化成全塞"区分开。"""


# ---------------------------------------------------------------- 准入名单

def sessions_with_facts(
    profiles: SqliteProfileRepository,
    messages: SqliteMessageRepository,
    *,
    exclude: Collection[str] = (),
) -> list[tuple[str, str]]:
    """**有事实的人** —— 手动 `rag_cli ingest` 的名单，也是 daily 的起点。

    **daily 不直接灌这一份**：它再过一道热度（`sessions_in_rag`）。这里只回答
    "这个人有没有可以记的事"，热度是另一条规矩，别混。

    `exclude` 是明确不进索引的 session_id（daily 的屏蔽名单）—— 手动
    `rag_cli ingest` 不传，保留"我想灌谁就灌谁"的口子。
    """
    excluded = {str(session_id) for session_id in exclude}
    pairs: dict[str, str] = {}
    for fact in profiles.list_facts(limit=0):
        if fact.session_id in excluded:
            continue
        pairs.setdefault(fact.session_id, fact.session_id)
    for session_id in pairs:
        session = messages.get_session(session_id)
        if session is not None and session.display_name:
            pairs[session_id] = session.display_name
    return sorted(pairs.items(), key=lambda pair: pair[1])


# daily 灌索引只维护**已经过热度准入**的人。缩过的、永久保留的照样维护 ——
# 缩索引只是"少留几段"，不是"不再进 RAG"。
RAG_INDEX_STATES = (RagState.IN, RagState.SHRUNK, RagState.PERMANENT)


class RagRegistryUnavailable(RuntimeError):
    """登记处读不出来 —— 灌索引这一轮**不灌，也不清**，等下一次每周判定写回来。"""


def sessions_in_rag(
    profiles: SqliteProfileRepository,
    messages: SqliteMessageRepository,
    *,
    registry_path: str | Path | None = None,
    exclude: Collection[str] = (),
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """把「有事实的人」按热度登记处拆成（该灌的, 不够热的）。

    **只有 daily 走这一条**（2026-11-01 定的）：灌索引要花嵌入钱，冷的人不该
    每天为它付钱，也不该被回复链检索到。准入规则在 `rag_lifecycle`：连热四周
    才进。

    `rag_cli ingest` 仍用 `sessions_with_facts` —— 那是手动"我想灌谁就灌谁"的口子。
    **注意它的有效期**：手动灌进去的人不写登记处，下一次 daily 的 `prune_except`
    会把他当"不够热"整片删掉（这条命令会先把名单和这句话打出来）。
    要长期留住一个人，只有一条路：等 weekly 把他判进登记处。
    """
    pairs = sessions_with_facts(profiles, messages, exclude=exclude)
    path = Path(registry_path or DEFAULT_REGISTRY_PATH)
    if not path.exists():
        # 登记处还没生成 = 还没有人被判定进过 RAG。这一轮不灌是对的，但**不能
        # 顺手 prune**：手动 `ingest` 过的分区还在，prune 会把它们当"没人达标"清光。
        raise RagRegistryUnavailable(
            f"RAG 登记处还没有（{path}）—— 这一轮不灌索引，也不清旧分区；"
            f"等每周那一轮判出第一档再来"
        )
    registry = JsonRagRegistry(path)
    if registry.corrupt:
        # 坏文件在每周判定那边按"谁都没达标"继续（不能让那一轮停），
        # 但灌索引不能这么干：拿空状态去 prune = 把所有人的分区一次清光。
        # 宁可这一轮不灌也不清，等下次 weekly 把登记处写回来。
        raise RagRegistryUnavailable(
            f"RAG 登记处读不出来（{registry.path}）—— 这一轮不灌索引，也不清旧分区"
        )
    admitted: list[tuple[str, str]] = []
    held: list[tuple[str, str]] = []
    for session_id, display_name in pairs:
        state = registry.state_of(session_id)
        if state in RAG_INDEX_STATES:
            admitted.append((session_id, display_name))
        else:
            held.append((session_id, display_name))
    return admitted, held


__all__ = [
    "MemoryIndexStack",
    "MemoryNotConfigured",
    "RAG_INDEX_STATES",
    "RagRegistryUnavailable",
    "build_index_stack",
    "sessions_in_rag",
    "sessions_with_facts",
]
