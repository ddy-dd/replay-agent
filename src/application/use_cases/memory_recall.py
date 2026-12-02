# src/application/use_cases/memory_recall.py
"""问 agent 的时候，把"跟这句话有关的记忆"捞出来 —— 记忆那条链的**出口**。

跟全塞那条路的区别就一句话：全塞给的是**最近的**，这里给的是**相关的**。
热聊的人攒到几百上千条时，只有这条能保证"她上次说的那件事"还在眼前。

做三件小事，都不发明东西：

1. 把**要回的那句话**（+ 对方在等我回的内容）嵌成向量；
2. 在**这个人的分区里**按余弦相似度取前 k 条（跨人绝不通）；
3. **高分的先放，低分的只当兜底**：`MIN_RECALL_SCORE` 以上的排前面，
   不够 10 条时才拿低分的补齐（低分那条可能只是弱相关，不是"没找到"）；
4. 按时间戳包成 `MemorySelection(mode=RECALL)`，交给上层摆进 prompt。

**取不到就空手回来，让上层决定退不退回全塞** —— 这里不替调用方做主，也不吞异常
（嵌入挂了要说出来，不能装作"这个人没记忆"）。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.serialization import load_time

from src.application.ports.embedding import EmbeddingProvider
from src.application.ports.vector_store import VectorStore
from src.domain.repositories.profile_repo import ProfileRepository
from src.domain.services.memory import (
    MemoryItem,
    MemoryMode,
    MemorySelection,
    recalled_memories,
)

DEFAULT_TOP_K = 20
# 相关度下限（余弦相似度，0~1）。**它是"优先线"，不是"生死线"**：
# 0.60 以上的先放前面；不够 10 条时才用下面的补齐。
#
# 0.60 是拿 text-embedding-v4 实测定的：真相关的事在 0.62~0.87
# （「每天洗澡」0.87、「橙子的事」0.62~0.69）；不相关的日常琐事挤在 0.44~0.55，
# 而且不管问什么都能凑满 top-k。**换嵌入模型要重新看这个数** —— 现在
# config.toml 里实际跑的是 qwen3.7-text-embedding-flash：
# 同一批事实在它上面的分布还没量过，0.60 只能当"起点"，别当校准结论。
MIN_RECALL_SCORE = 0.60


class MemoryRecallUseCase:
    def __init__(
        self,
        *,
        embedding: EmbeddingProvider,
        store: VectorStore,
        facts: ProfileRepository,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        self._embedding = embedding
        self._store = store
        self._facts = facts
        self._top_k = top_k

    def recall(self, session_id: str, query: str, *, k: int | None = None) -> MemorySelection:
        """按 `query` 取这个人的记忆。**空查询返回空**（不是"取最近的"）——
        没有要回的话就没法判相关性，那种情况上层该走全塞。"""
        query = (query or "").strip()
        total = self._total(session_id)
        if not query or total == 0:
            # 没话要回、或者这个人本来就没记忆 —— 直接空手回来，**别为它调一次嵌入**。
            # `mode` 要写成 RECALL：这次走的就是"按话找"，只是没找。留默认的 ALL
            # 会让报告写成"按时间全带 0 条"，看着像走了另一条路（2026-11-02 修）。
            return MemorySelection(total=total, mode=MemoryMode.RECALL)
        vector = self._embedding.embed_one(query)
        # 先查，拿到原始有序结果（分数从高到低）
        raw_hits = self._store.search(
            vector,
            k=k or self._top_k,
            filters={"session_id": session_id}
        )
        # 高分合格的
        good_hits = [hit for hit in raw_hits if hit.score >= MIN_RECALL_SCORE]
        # 低分兜底的（剩下的，同样有序）
        bad_hits = [hit for hit in raw_hits if hit.score < MIN_RECALL_SCORE]

        # 先放高分，不够再拿低分补齐，最多取10条
        hits = (good_hits + bad_hits)[:10]

        # 索引比事实旧：删掉的片段、force 重抽顶掉的事实，向量还躺在索引里。
        # 不过这道筛的话，模型会把**已经不存在的事**当成记忆说出来。
        alive = self._facts.existing_fact_ids(session_id)
        items = [
            item
            for item in (self._to_item(hit, alive) for hit in hits)
            if item is not None
        ]
        # 顺手数一下索引里有多少条 —— 灌库是手动的一步，索引多半比事实旧，
        # 差多少要让上层说得出来（这次查到的只是"索引里有的那些"）
        return recalled_memories(
            items, total=total, indexed=self._store.count_session(session_id)
        )

    def _total(self, session_id: str) -> int:
        """这个人的记忆一共多少条 —— 报告里要跟"这次带了几条"对得上。"""
        return self._facts.count_facts(session_id)

    @staticmethod
    def _to_item(hit, alive: set[str]) -> MemoryItem | None:
        payload = hit.payload or {}
        statement = str(payload.get("statement") or "").strip()
        if not statement:
            # 索引里有一条读不出内容 —— 跳过，但别猜（宁可不给，不要给一句编的）
            return None
        fact_id = str(payload.get("fact_id") or hit.key)
        if fact_id not in alive:
            # 幽灵条目：索引还在，事实已经删了（删片段 / 重抽顶掉 / 换库）。
            return None
        return MemoryItem(
            statement=statement,
            observed_at=load_time(payload.get("observed_at")),
            fact_id=fact_id,
            category=str(payload.get("category") or ""),
            score=float(hit.score),
        )


def joined_query(said: str, waiting: Sequence[object] = ()) -> str:
    """要回的那句话 + 对方在等我回的那几条（**一起嵌**，判别相关性的信息更多）。
    `waiting` 里的东西只取 `.content`，让这个函数不依赖具体实体类型。"""
    parts = [str(said or "").strip()]
    parts.extend(str(getattr(item, "content", "") or "").strip() for item in waiting)
    return " ".join(part for part in parts if part)


__all__ = ["DEFAULT_TOP_K", "MIN_RECALL_SCORE", "MemoryRecallUseCase", "joined_query"]
