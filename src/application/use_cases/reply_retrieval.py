# src/application/use_cases/reply_retrieval.py
"""从过往记录里"找回我当初是怎么回的" —— demo 的检索那一半。

**索引单位不是消息，也不是片段，是「回复对」**：同一个片段里，对方连着说的几句
（stimulus）+ 我紧接着的回话（response）。理由很直接 —— 用户要的是
"从过往记录找到合适的回复语句"，那索引就该以"什么话 → 我怎么回"为单位存，
而不是以段落为单位。切法用的是 `conversation_chunker.select_dyads`，跟画像那边同源。

**只索引配得成对的**：只有对方说、我没回的，索引它没意义（没有"我该怎么回"的样本）。
这类会被显式计数，不静默丢。

（分层备注：这里 import 了 `infrastructure/rag/chunking`，跟 `profile_refresh.py`
是同一个做法。理想情况这个切块器是纯逻辑、该放 domain —— 现状如此，先跟着来。）
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from src.application.dtos.rag_result import (
    ReplyIndexStats,
    RetrievalResult,
    RetrievedReply,
)
from src.application.ports.embedding import EmbeddingProvider
from src.application.ports.vector_store import VectorStore
from src.domain.entities.chat_message import ChatMessage
from src.domain.services.conversation_chunker import select_dyads, split_episodes

DEFAULT_TOP_K = 5


def _join(messages: Sequence[ChatMessage], limit: int = 6) -> str:
    """把连续几条合成一段文本 —— 检索的单位是一"轮"，不是一句话。"""
    parts = [m.content.strip() for m in messages if (m.content or "").strip()]
    return " / ".join(parts[-limit:])


class ReplyRetrievalUseCase:
    def __init__(
        self,
        *,
        embedding: EmbeddingProvider,
        store: VectorStore,
        gap_minutes: int = 30,
        min_chars: int = 8,
    ) -> None:
        self._embedding = embedding
        self._store = store
        self._gap_minutes = gap_minutes
        self._min_chars = min_chars

    # ---- 建索引 ----

    def build(
        self,
        session_id: str,
        messages: Sequence[ChatMessage],
        *,
        is_group: bool = False,
        now: datetime | None = None,
    ) -> ReplyIndexStats:
        episodes, _tail = split_episodes(
            messages,
            session_id=session_id,
            is_group=is_group,
            gap_minutes=self._gap_minutes,
            min_chars=self._min_chars,
            now=now,
        )

        stimuli: list[str] = []
        payloads: list[dict] = []
        keys: list[str] = []
        unpaired = 0

        for episode in episodes:
            for index, (their, mine) in enumerate(select_dyads(episode)):
                if not their or not mine:
                    unpaired += 1
                    continue
                stimulus = _join(their)
                response = _join(mine)
                if not stimulus or not response:
                    unpaired += 1
                    continue
                keys.append(f"{session_id}::{episode.episode_id}::{index}")
                stimuli.append(stimulus)
                payloads.append(
                    {
                        "session_id": session_id,
                        "episode_id": episode.episode_id,
                        "stimulus": stimulus,
                        "response": response,
                        "when": their[0].timestamp.isoformat(),
                    }
                )

        vectors = self._embedding.embed(stimuli) if stimuli else []
        # 条数对不上就整批不灌：`zip` 会悄悄少灌几条，而"索引里少了一半"
        # 事后完全看不出来（跟 MemoryIndexUseCase 一个口径）
        if len(vectors) != len(stimuli):
            raise ValueError(
                f"嵌入返回 {len(vectors)} 条，这批发出去 {len(stimuli)} 条 —— 对不上，不灌"
            )
        empty = 0
        indexed = 0
        for key, vector, payload in zip(keys, vectors, payloads):
            if not any(vector):
                empty += 1               # 纯表情/纯占位符，归一化后什么都不剩
                continue
            self._store.upsert(key, vector, payload)
            indexed += 1

        return ReplyIndexStats(
            session_id=session_id,
            messages=len(messages),
            episodes=len(episodes),
            dyads=len(keys),
            unpaired=unpaired,
            empty_vectors=empty,
            indexed=indexed,
        )

    # ---- 检索 ----

    def ask(self, session_id: str, query: str, k: int = DEFAULT_TOP_K) -> list[RetrievedReply]:
        vector = self._embedding.embed([query])[0]
        if not any(vector):
            return []
        # **按人收窄 KNN，而不是全局取完再筛**。以前是
        # `search(vector, k=k*3)` 然后丢掉别人的条目：全局前 3k 条里要是被别人
        # （尤其热聊的人）占满，这个人的相关回复对就整个掉在外面，后筛之后
        # 只剩空结果 —— 不报错，看着像"没有相似的过往回复"。
        # 内存和 sqlite-vec 两份实现都支持 filters（见 vector_store.py 的约定）。
        hits = self._store.search(
            vector, k=k, filters={"session_id": session_id}
        )
        return [
            RetrievedReply(
                score=hit.score,
                stimulus=hit.payload.get("stimulus", ""),
                response=hit.payload.get("response", ""),
                when=datetime.fromisoformat(hit.payload["when"]),
                episode_id=hit.payload.get("episode_id", ""),
            )
            for hit in hits
        ]

    def run(self, session_id: str, query: str, k: int = DEFAULT_TOP_K,
            stats: ReplyIndexStats | None = None) -> RetrievalResult:
        return RetrievalResult(
            session_id=session_id,
            query=query,
            stats=stats or ReplyIndexStats(session_id=session_id),
            hits=tuple(self.ask(session_id, query, k=k)),
        )


__all__ = ["DEFAULT_TOP_K", "ReplyRetrievalUseCase"]
