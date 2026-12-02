# src/application/use_cases/memory_index.py
"""把"这个人说过的事"灌进向量库 —— 记忆那条链的**进口**。

在它之前，事实只走到画像（然后被压成几条结论）；到这儿，事实才真进了检索库。
单位是**一条事实**（一句话 + 发生时间），主键是 `fact_id`：

- **幂等**：同一条事实重灌是覆盖，不是叠加（换了嵌入模型、改了抽取 prompt，
  重跑一遍就对齐了）；
- **重建 = 先删这个人的分区，再全灌**（`delete_session` + 重灌）。**不重抽事实**，
  所以只花嵌入钱 —— 事实是花钱抽过一次的，向量只是它的派生物；
- 调用**用例这层分批**（`batch_size`，百炼一次最多 10 条）：这样"调了几次"数得清、
  报告里说得出来，也不指望每个嵌入实现都自己会分批。

**现在是按 `fact_id` 增量**：库里已经有的事实跳过，事实表里已经不在的旧向量清掉。
不再每天把几千条事实重嵌一遍（最多的人 2408 条，一天 241 次调用）。
全量重建仍然保留给手动 `rag_cli ingest` —— 换嵌入模型时需要它。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from src.application.dtos.rag_result import MemoryIndexStats
from src.application.ports.embedding import EmbeddingProvider
from src.application.ports.vector_store import VectorStore
from src.domain.repositories.profile_repo import ProfileRepository

DEFAULT_BATCH = 10      # 百炼的硬上限；别的厂商可以调
INDEX_KIND = "fact"     # payload 里的标记：这条从哪里来（将来灌原话就是另一个值）


class MemoryIndexUseCase:
    def __init__(
        self,
        *,
        facts: ProfileRepository,
        embedding: EmbeddingProvider,
        store: VectorStore,
        batch_size: int = DEFAULT_BATCH,
    ) -> None:
        self._facts = facts
        self._embedding = embedding
        self._store = store
        self._batch_size = max(1, batch_size)

    @property
    def model(self) -> str:
        """写进报告用：这一版索引是哪套嵌入建的（换模型就得重灌）。"""
        return getattr(self._embedding, "model", type(self._embedding).__name__)

    @property
    def dimension(self) -> int:
        return int(getattr(self._embedding, "dimension", 0) or 0)

    def index_session(
        self,
        session_id: str,
        *,
        display_name: str = "",
        rebuild: bool = True,
        incremental: bool = False,
        dry_run: bool = False,
    ) -> MemoryIndexStats:
        """灌一个人。

        - 默认（`rebuild=True, incremental=False`）：先删这个人的分区，再全灌。
          手动 `rag_cli ingest` 走这条 —— 换嵌入模型后必须用它。
        - `incremental=True`：只嵌索引里还没有的事实，并清掉事实表里已经
          不在的旧向量。daily 走这条，不再每天把几千条重嵌一遍。
        - `rebuild=False`：只补新事实，不删旧的（留给"只想加一条"的场合）。
        """
        facts = self._facts.list_facts(session_id, limit=0, newest_first=True)
        if dry_run:
            return MemoryIndexStats(
                session_id=session_id, display_name=display_name, facts=len(facts),
                model=self.model, dimension=self.dimension, dry_run=True,
            )

        if rebuild and not incremental:
            dropped = self._store.delete_session(session_id)
            todo = facts
        else:
            existing = self._store.fact_ids_session(session_id)
            wanted = {fact.fact_id for fact in facts}
            todo = [fact for fact in facts if fact.fact_id not in existing]
            dropped = 0
            if incremental:
                # 事实被重抽/清掉后，索引里那些"已经不在了"的也要一起清 ——
                # 否则回复链还能检索到一句已经删掉的话。
                stale = existing - wanted
                if stale:
                    dropped = self._store.delete_where(
                        lambda payload: payload.get("session_id") == session_id
                        and str(payload.get("fact_id")) in stale
                    )

        batches = 0
        embedded = 0
        dimension = self.dimension
        for start in range(0, len(todo), self._batch_size):
            chunk = todo[start:start + self._batch_size]
            vectors = self._embedding.embed([fact.statement for fact in chunk])
            batches += 1
            if len(vectors) != len(chunk):
                # 少一条就整体停：宁可这次不灌，也不要"索引里有一条张冠李戴"
                raise ValueError(
                    f"嵌入返回 {len(vectors)} 条，这批发出去 {len(chunk)} 条 —— 对不上，不灌"
                )
            for fact, vector in zip(chunk, vectors):
                self._store.upsert(fact.fact_id, vector, self._payload(fact))
                embedded += 1
            if vectors:
                dimension = len(vectors[0])

        return MemoryIndexStats(
            session_id=session_id,
            display_name=display_name,
            facts=len(facts),
            dropped=dropped,
            embedded=embedded,
            batches=batches,
            model=self.model,
            dimension=dimension,
        )

    def index_many(
        self,
        sessions: Sequence[tuple[str, str]],
        *,
        rebuild: bool = True,
        incremental: bool = False,
        dry_run: bool = False,
    ) -> tuple[MemoryIndexStats, ...]:
        """`sessions` 是 (session_id, display_name) 的列表 —— 谁该灌由调用方定：
        daily 传**热度达标**的那批（`sessions_in_rag`），手动 `rag_cli ingest`
        传**有事实的全部**（人工补灌的口子）。"""
        return tuple(
            self.index_session(
                session_id,
                display_name=name,
                rebuild=rebuild,
                incremental=incremental,
                dry_run=dry_run,
            )
            for session_id, name in sessions
        )

    def prune_except(self, keep: Collection[str]) -> tuple[tuple[str, int], ...]:
        """把不在 `keep` 里的分区整片删掉。

        索引是派生数据：某个人的事实已经被清了、或者被 daily 屏蔽了，他的
        旧向量就不该继续留在检索库里。返回 (session_id, 删了几条)。
        """
        wanted = {str(session_id) for session_id in keep}
        removed: list[tuple[str, int]] = []
        for session_id in sorted(self._store.session_ids() - wanted):
            dropped = self._store.delete_session(session_id)
            if dropped:
                removed.append((session_id, dropped))
        return tuple(removed)

    @staticmethod
    def _payload(fact) -> dict[str, object]:
        """要过滤的字段（`session_id`）必须放在**顶层** —— 端口是这么约定的；
        其余整包存着，取回时原样还给上层。"""
        return {
            "session_id": fact.session_id,
            "fact_id": fact.fact_id,
            "statement": fact.statement,
            "observed_at": fact.observed_at.isoformat(),
            "category": fact.category.value,
            "subject": fact.subject.value,
            "kind": INDEX_KIND,
        }


__all__ = ["DEFAULT_BATCH", "INDEX_KIND", "MemoryIndexUseCase"]
