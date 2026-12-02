# src/application/ports/vector_store.py
"""向量库端口 —— 增、查、删、看规模。

`delete_where` 是这一格的关键：RAG 生命周期里的"缩索引"和"踢出"最终都落到
它身上，而且**只能删索引里的东西**，不许碰消息表。索引是派生数据。

生产建议 `sqlite-vec`（0 依赖、有 macosx_11_0_arm64 轮子），demo 用内存实现。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class VectorStoreError(RuntimeError):
    """向量库这一格坏了：维度对不上、扩展没装上、表建不起来……"""


@dataclass(frozen=True)
class VectorHit:
    key: str
    score: float                 # 余弦相似度，越大越像
    payload: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class VectorStore(Protocol):
    """向量库（按 key 覆盖写、按相似度查、按条件删）。

    实现见：
    - `infrastructure/rag/vector_store/sqlite_vec_store.py`（`SqliteVecStore`，生产）
    - `infrastructure/rag/vector_store/inmemory_vector_store.py`（`InMemoryVectorStore`，内存实现/测试）
    """

    def upsert(self, key: str, vector: Sequence[float], payload: dict[str, Any]) -> None:
        """按 key 覆盖写入。同一个 key 重复写不会变成两条 —— 幂等。

        约定：**要拿来过滤的字段必须同时放在 payload 顶层**（现在只有
        `session_id`）。查的时候按它分区，这样过滤在库那头做，而不是取回一堆
        再在 Python 里筛 —— 后者在几千条时会慢得没道理。
        """

    def search(
        self,
        vector: Sequence[float],
        k: int = 5,
        *,
        filters: Mapping[str, object] | None = None,
    ) -> list[VectorHit]:
        """按余弦相似度返回前 k 条。`filters` 是"这些字段等于这些值"的收窄条件。"""

    def delete_where(self, predicate: Callable[[dict[str, Any]], bool]) -> int:
        """按元数据删，返回删了几条。缩索引走这里。"""

    def delete_session(self, session_id: str) -> int:
        """整片删掉一个人的记忆，返回删了几条。**重建走的就是这一条** ——
        不是 `delete_where` 的语法糖，而是它快得多（库那头按分区删，不用把
        payload 全取回 Python 里挨个判）。"""

    def clear(self) -> int:
        """清空。索引随时能从消息重建，所以这不是破坏性操作。"""

    def count_session(self, session_id: str) -> int:
        """这个人的分区里有多少条。

        **不是"查一下有几条"这么简单**：灌库是手动的一步，索引可能比事实旧。
        检索那条路拿它跟事实条数一比，就能说出"这次查到的只是索引里有的那些" ——
        不说的话，"没查出来"会被模型当成"没发生过"。
        """

    def fact_ids_session(self, session_id: str) -> set[str]:
        """这个人的分区里已经有哪些 fact_id —— 增量灌库靠它跳过不用重嵌的。"""

    def session_ids(self) -> set[str]:
        """索引里存在哪些人的分区 —— 清理孤儿分区（事实已经没了）用。"""

    @property
    def size(self) -> int:
        """当前条数。"""
