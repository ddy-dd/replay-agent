# src/application/ports/embedding.py
"""文本嵌入端口。

**现状要写清楚**：DeepSeek 没有 embedding 接口（只有 chat completions），所以分两种情形：

- **配了嵌入 key**（现在走阿里百炼 `text-embedding-v4`，OpenAI 兼容协议）→
  用真语义嵌入，记忆按"跟这句话相不相关"检索；
- **没配**（默认）→ 退回**本地占位实现**（字符 n-gram 哈希，不懂语义），
  或者干脆不检索、把记忆全塞进 prompt（回复链路就是这么退化的）。

换实现只需要再写一个实现这个 Protocol 的类，其余一层都不用动。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


class EmbeddingError(RuntimeError):
    """嵌入失败：没配 key、网络、限流、批量超限、返回条数对不上……"""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """把一段文本变成向量。

    实现见 `infrastructure/rag/embedding/dashscope_embedding.py`（`DashScopeEmbedding`，
    真正的语义嵌入）；没配 key 时用 `infrastructure/rag/embedding/hash_embedding.py`
    （`HashedNgramEmbedding`，本地字符 n-gram 占位实现，不懂语义）。
    """

    @property
    def dimension(self) -> int:
        """向量维度。落库建表要用，构建索引和查询必须一致。"""

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """批量嵌入。返回的顺序必须和输入一致。"""

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]
