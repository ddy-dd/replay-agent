# src/infrastructure/rag/embedding/hash_embedding.py
"""嵌入实现 —— demo 用**本地哈希 n-gram** 顶一下。

    ★ 这个东西不懂语义。★

它把文本切成字符 n-gram，用哈希撒进固定维度的桶里，再做 L2 归一化。效果是
"字面重合越多越像" —— 找得到"你回来吃饭不"和"回来吃饭吗"，
**找不到**"吃了吗"和"晚饭怎么解决"。

它在这里的唯一职责是**让整条链路真的转起来**：能建索引、能检索、能看见结果长什么样。
**不能拿它判断 RAG 好不好用** —— 那是换真嵌入之后才谈得上的事。

为什么不用现成库：`langchain-text-splitters` 会拖进 `langchain-core`（含 langsmith 等
十来个直接依赖），而 DeepSeek 又没有 embedding 接口。这一格是**要换掉的**，
所以先写一个零依赖的，换的时候只动这个文件。

用 crc32 而不是内置 `hash()`：Python 的字符串 hash 带随机种子（PYTHONHASHSEED），
**同一条消息两次运行会得到不同向量**，索引直接废掉。必须用稳定的哈希。
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

DEFAULT_DIMENSION = 512
DEFAULT_NGRAMS = (1, 2, 3)
_NOISE = re.compile(r"[\s　]+")
# 表情/占位符本身不带语义，混进来只会让"都有表情"变得像"内容相似"
_PLACEHOLDERS = ("[表情]", "[图片]", "[语音]", "[视频]", "[文件]", "[位置]", "[链接]")


def _normalize(text: str) -> str:
    text = _NOISE.sub("", (text or "").casefold())
    for token in _PLACEHOLDERS:
        text = text.replace(token, "")
    return text


@dataclass
class HashedNgramEmbedding:
    """字符 n-gram 哈希嵌入。**占位实现，见文件头。**"""

    dimension: int = DEFAULT_DIMENSION
    ngrams: tuple[int, ...] = DEFAULT_NGRAMS

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        cleaned = _normalize(text)
        if not cleaned:
            return vector

        for n in self.ngrams:
            if len(cleaned) < n:
                continue
            for start in range(len(cleaned) - n + 1):
                gram = cleaned[start:start + n]
                bucket = zlib.crc32(gram.encode("utf-8")) % self.dimension
                # 长 gram 更有信息量，给点权重；1-gram 太泛，压低
                vector[bucket] += 1.0 + 0.5 * (n - 1)

        norm = sum(value * value for value in vector) ** 0.5
        if norm == 0.0:
            return vector
        return [value / norm for value in vector]


__all__ = ["HashedNgramEmbedding", "DEFAULT_DIMENSION", "DEFAULT_NGRAMS"]
