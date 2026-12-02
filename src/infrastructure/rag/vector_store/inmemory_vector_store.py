# src/infrastructure/rag/vector_store/inmemory_vector_store.py
"""向量库 —— demo 用内存实现（余弦 = 点积，因为向量已经 L2 归一化）。

生产建议换 `sqlite-vec`：0 依赖、有 macosx_11_0_arm64 轮子、跟现有的 SQLite
同一份文件。换的时候只改这个文件，用例层认的是 `application/ports/vector_store.py`。

**这里的东西全都是派生数据**：删了能从消息重建。所以 `clear()` / `delete_where()`
不需要备份，缩索引也不怕缩错 —— 重跑一遍就回来了。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.application.ports.vector_store import VectorHit


@dataclass
class InMemoryVectorStore:
    _items: dict[str, tuple[list[float], dict[str, Any]]] = field(default_factory=dict, repr=False)

    def upsert(self, key: str, vector: Sequence[float], payload: dict[str, Any]) -> None:
        self._items[key] = (list(vector), dict(payload))

    def search(
        self,
        vector: Sequence[float],
        k: int = 5,
        *,
        filters: Mapping[str, object] | None = None,
    ) -> list[VectorHit]:
        scored: list[VectorHit] = []
        query = list(vector)
        for key, (stored, payload) in self._items.items():
            if len(stored) != len(query):
                continue                       # 维度对不上直接跳过，别算出一个错的相似度
            if filters and any(payload.get(field) != value for field, value in filters.items()):
                continue
            score = sum(a * b for a, b in zip(stored, query))
            if score > 0.0:
                # 跟两条没关系的不给（余弦正交或反向）。**sqlite_vec_store 里
                # 那条同名判断得跟着一起改** —— 两种实现的口径不能各说各的
                scored.append(VectorHit(key=key, score=score, payload=payload))
        scored.sort(key=lambda hit: hit.score, reverse=True)
        return scored[:k]

    def delete_where(self, predicate: Callable[[dict[str, Any]], bool]) -> int:
        doomed = [key for key, (_, payload) in self._items.items() if predicate(payload)]
        for key in doomed:
            del self._items[key]
        return len(doomed)

    def delete_session(self, session_id: str) -> int:
        return self.delete_where(lambda payload: payload.get("session_id") == session_id)

    def count_session(self, session_id: str) -> int:
        return sum(
            1 for _, payload in self._items.values() if payload.get("session_id") == session_id
        )

    def fact_ids_session(self, session_id: str) -> set[str]:
        return {
            key for key, (_, payload) in self._items.items()
            if payload.get("session_id") == session_id
        }

    def session_ids(self) -> set[str]:
        return {
            str(payload.get("session_id"))
            for _, payload in self._items.values()
            if payload.get("session_id")
        }

    def clear(self) -> int:
        count = len(self._items)
        self._items.clear()
        return count

    @property
    def size(self) -> int:
        return len(self._items)


__all__ = ["InMemoryVectorStore"]
