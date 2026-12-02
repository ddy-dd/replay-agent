# src/infrastructure/rag/vector_store/sqlite_vec_store.py
"""向量库（真）—— sqlite-vec，跟消息、画像挤在同一个 `reply_agent.db` 里。

为什么是它，而不是 Qdrant / Milvus / Chroma：

- **没有第二个服务**：一个 SQLite 扩展（几十 KB 的轮子，C 实现），不占端口、
  不用 Docker、不开后台进程。这是个单人 Mac 上的本地工具，为它上服务不值。
- **本来就是这么定的**：`vector_store.py`（内存那份）和 `ports/vector_store.py`
  的文件头都写着"生产建议换 sqlite-vec"。

假数据、真数据都落这一张表（vec0 虚拟表）：

    CREATE VIRTUAL TABLE memory_vector USING vec0(
        fact_id     TEXT PRIMARY KEY,   -- 幂等键：同一条事实重灌是覆盖，不是叠加
        session_id  TEXT,               -- 按人分区：只在这个人的记忆里找
        embedding   float[N] distance_metric=cosine,   -- N = 维度，**写死在表定义里**
        observed_at TEXT,
        +payload    TEXT                -- 其余字段整包 json 存着，取回时原样还给你
    );

**距离用余弦，不是默认的 L2**：语义相似度看方向不看长度，而且余弦不受文本长短影响
（实测：同向但长一倍的两条，余弦距离都是 0）。端口约定"越大越像"，所以这里把
距离翻成 `score = 1 - distance`（余弦距离 0~2 → 相似度 1~-1），跟内存那份（向量已
归一化，点积就是余弦）口径一致 —— 换实现不会让"像不像"的阈值跟着变。

**三条硬约束，踩过才知道**：

1. `float[N]` 的 N 建表时就定死了。换嵌入模型/换维度**必须 `DROP TABLE` 重建**
   （写进去的时候才报 `Dimension mismatch`，建表那步看不出来）。
   `dimension()` 就是拿来先比一下、早点报清楚的。
2. 元数据过滤**只支持 `=` `!=` `>` `>=` `<` `<=` `BETWEEN`**，不支持 `LIKE`/`IS NULL`。
   我们只用 `=`（按 session_id 收窄），够。
3. 这里的**全是派生数据**：删了能从消息 + 事实重建（重灌只花嵌入钱，不重抽）。

向量用 `sqlite_vec.serialize_float32` 打包（float32，不是 json）——
json 存 1024 维要多占十几倍空间，而且查询时还得解。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import sqlite_vec

from src.application.ports.vector_store import VectorHit, VectorStoreError

TABLE = "memory_vector"


def _serialize(vector: Sequence[float]) -> bytes:
    return sqlite_vec.serialize_float32(list(vector))


class SqliteVecStore:
    """sqlite-vec 上的向量表。跟 `InMemoryVectorStore` 同一个端口，换过来只动这一行。"""

    def __init__(self, db_path: str | Path, *, dimension: int, table: str = TABLE) -> None:
        self._path = Path(db_path)
        self._dimension = dimension
        self._table = table
        self._conn = sqlite3.connect(str(self._path))
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.enable_load_extension(True)
            sqlite_vec.load(self._conn)
        except (sqlite3.Error, OSError) as error:
            # 有些 Python 构建把扩展加载禁了（或轮子没装）—— 报清楚是哪一步、
            # 而不是等第一次查询时冒出一句看不懂的 sqlite 错误
            raise VectorStoreError(
                f"装不上 sqlite-vec 扩展（{error}）—— 装一下：pip install sqlite-vec；"
                f"如果这个 Python 禁用了扩展加载，就没法用这一格"
            ) from error
        finally:
            self._conn.enable_load_extension(False)
        self._create()

    # ---- 建表 ----

    def _create(self) -> None:
        self._conn.execute(
            f"""CREATE VIRTUAL TABLE IF NOT EXISTS {self._table} USING vec0(
                    fact_id    TEXT PRIMARY KEY,
                    session_id TEXT,
                    embedding  float[{self._dimension}] distance_metric=cosine,
                    observed_at TEXT,
                    +payload   TEXT
                )"""
        )
        self._conn.commit()

    def dimension(self) -> int:
        """表里那根向量是多少维 —— 换嵌入模型前先拿它比一下，别等写的时候才炸。"""
        row = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = ?", (self._table,)
        ).fetchone()
        if row is None or not row[0]:
            return 0
        marker = f"float["
        start = str(row[0]).find(marker)
        if start < 0:
            return 0
        return int(str(row[0])[start + len(marker):].split("]")[0])

    # ---- 端口实现 ----

    def upsert(self, key: str, vector: Sequence[float], payload: dict[str, Any]) -> None:
        if len(vector) != self.dimension():
            raise VectorStoreError(
                f"向量维度对不上：表是 {self.dimension()} 维，来的是 {len(vector)} 维。"
                f"换了嵌入模型就得 DROP TABLE {self._table} 重建（重灌不花钱重抽，只花嵌入钱）"
            )
        with self._conn:                        # vec0 没有 upsert，先删后插
            self._conn.execute(f"DELETE FROM {self._table} WHERE fact_id = ?", (key,))
            self._conn.execute(
                f"""INSERT INTO {self._table}
                        (fact_id, session_id, embedding, observed_at, payload)
                    VALUES (?, ?, ?, ?, ?)""",
                (
                    key,
                    str(payload.get("session_id", "")),
                    _serialize(vector),
                    str(payload.get("observed_at", "")),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )

    def search(
        self,
        vector: Sequence[float],
        k: int = 5,
        *,
        filters: Mapping[str, object] | None = None,
    ) -> list[VectorHit]:
        if len(vector) != self.dimension():
            raise VectorStoreError(
                f"查询向量是 {len(vector)} 维，表是 {self.dimension()} 维 —— 索引得重建"
            )
        where: list[str] = []
        params: list[object] = []
        for field, value in (filters or {}).items():
            if field not in ("session_id", "observed_at"):
                # 只有建表时声明成列的字段能过滤；其余整包在 payload 里，进来先拦住
                raise VectorStoreError(f"字段 {field!r} 不是这一张表的过滤列")
            where.append(f"AND {field} = ?")
            params.append(str(value))
        sql = (
            f"SELECT fact_id, distance, payload FROM {self._table}"
            f" WHERE embedding MATCH ? AND k = ? {' '.join(where)}"
            f" ORDER BY distance"
        )
        rows = self._conn.execute(sql, [_serialize(vector), int(k), *params]).fetchall()
        hits: list[VectorHit] = []
        for row in rows:
            # 端口说的是"越大越像"，vec0 给的是距离（**越小越像**）——
            # 在边界上换成相似度，免得两种实现各说各的
            score = 1.0 - float(row["distance"])
            if score <= 0.0:
                # **跟两条没关系的不给**（余弦正交或反向）。这条两种实现都得做，
                # 否则同一次查询换个实现会多冒出几条不相干的事 —— 而且 KNN 是
                # 先取 k 条再过滤，所以"要 20 条"可能回来得少，这是有意的
                continue
            hits.append(
                VectorHit(
                    key=row["fact_id"],
                    score=score,
                    payload=json.loads(row["payload"] or "{}"),
                )
            )
        return hits

    def delete_where(self, predicate: Callable[[dict[str, Any]], bool]) -> int:
        doomed = [
            row["fact_id"]
            for row in self._conn.execute(f"SELECT fact_id, payload FROM {self._table}")
            if predicate(json.loads(row["payload"] or "{}"))
        ]
        if not doomed:
            return 0
        with self._conn:
            self._conn.executemany(
                f"DELETE FROM {self._table} WHERE fact_id = ?", [(key,) for key in doomed]
            )
        return len(doomed)

    def delete_session(self, session_id: str) -> int:
        """整片删掉一个人的记忆 —— 重建走的就是这一条（不重抽事实，只重嵌入）。"""
        before = self.size
        with self._conn:
            self._conn.execute(f"DELETE FROM {self._table} WHERE session_id = ?", (session_id,))
        return before - self.size

    def clear(self) -> int:
        count = self.size
        with self._conn:
            self._conn.execute(f"DELETE FROM {self._table}")
        return count

    @property
    def size(self) -> int:
        return int(self._conn.execute(f"SELECT COUNT(*) AS n FROM {self._table}").fetchone()["n"])

    def count_session(self, session_id: str) -> int:
        row = self._conn.execute(
            f"SELECT COUNT(*) AS n FROM {self._table} WHERE session_id = ?", (session_id,)
        ).fetchone()
        return int(row["n"])

    def fact_ids_session(self, session_id: str) -> set[str]:
        rows = self._conn.execute(
            f"SELECT fact_id FROM {self._table} WHERE session_id = ?", (session_id,)
        )
        return {str(row["fact_id"]) for row in rows}

    def session_ids(self) -> set[str]:
        rows = self._conn.execute(f"SELECT DISTINCT session_id FROM {self._table}")
        return {str(row["session_id"]) for row in rows if row["session_id"]}

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteVecStore":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


__all__ = ["SqliteVecStore", "TABLE"]
