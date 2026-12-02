# src/infrastructure/rag/embedding/dashscope_embedding.py
"""阿里百炼（DashScope）的嵌入 —— 走它的 **OpenAI 兼容**协议，所以跟现有大模型
客户端是同一套写法和同一个 base_url 概念，换硅基流动只是改两个配置。

    POST {base_url}/embeddings
    {"model": "text-embedding-v4", "input": [...], "dimensions": 1024}
    -> {"data": [{"index": 0, "embedding": [...]}, ...], "usage": {...}}

**踩过的坑（官网上写着的）**：

1. **单次最多 10 条**，第 11 条直接报
   `batch size is invalid, it should not be larger than 10` —— 所以这里必须自己分批，
   不能把几百条事实一把塞进去。分批大小做成参数，别写死（换厂商规矩不一样）。
2. `text-embedding-v4` 支持 2048/1536/1024(默认)/768/512/256/128/64；v3 没有 2048/1536。
   **维度决定向量库那张表的 `float[N]`，改维度要重建表** —— 所以维度跟模型名一起落配置。
3. 每条文本上限 8192 token，超了会被截断（我们的输入是一句话的事实，够不到）。
4. 稀疏向量（sparse）在这个兼容接口里**不支持**，要稠密就走默认的 dense。

只依赖标准库（urllib），跟 `llm_adapter.py` 一样。

出网**只走 IPv4**（`src/infrastructure/net/ipv4_http.py`）：这台机器的 IPv6 出口会碰黑洞，
每条地址白等一整个 timeout，一批 10 条就卡 60 秒。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.application.ports.embedding import EmbeddingError
from src.application.ports.llm_call_log import CallRecord, LlmCallLog, clip
from src.infrastructure.net import ipv4_http

# 百炼的硬上限。别的厂商不一样，所以它是**默认值**，不是常量。
MAX_BATCH = 10
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_MODEL = "text-embedding-v4"
DEFAULT_DIMENSION = 1024


@dataclass
class DashScopeEmbedding:
    """OpenAI 兼容的嵌入客户端。**同一个类也能接硅基流动**（改 base_url + model）。"""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    dimension: int = DEFAULT_DIMENSION
    timeout: int = 60
    batch_size: int = MAX_BATCH
    max_retries: int = 2

    # 记账（跟大模型那份一个道理：给自己看花了多少）
    calls: int = 0
    texts: int = 0
    total_tokens: int = 0
    # **每次请求一行流水**（2026-10-22 加）。不加的话后台只看得到大模型那一次调用，
    # 而嵌入也是要花钱的 —— 旅游一轮就是 5 次（五条问法各嵌一次），页面上却只显示 1 次。
    call_log: LlmCallLog | None = field(default=None, repr=False)
    # 这一批嵌入是替谁干的（`embed:travel` / `embed:memory`）。由组合根给 ——
    # 同一个类在不同链上干不同的活，标签不能写死在类里。
    purpose: str = "embed"
    # 要不要把原文也存进流水（跟大模型那格一个开关，见 config 的 llm.log_payload）
    log_payload: bool = True
    _known_dimension: int = field(default=0, repr=False, init=False)

    # ---- 端口实现 ----
    # （`dimension` 就是上面那个字段，端口要的属性名正好同名，不用再包一层）

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        items = [text if text and text.strip() else "（空）" for text in texts]
        if not items:
            return []
        vectors: list[list[float]] = []
        step = max(1, min(self.batch_size, MAX_BATCH))
        for start in range(0, len(items), step):
            vectors.extend(self._embed_batch(items[start:start + step]))
        return vectors

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]

    # ---- 内部 ----

    def _endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/embeddings"):
            return base
        return f"{base}/embeddings"

    def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        started = time.monotonic()
        payload = {"model": self.model, "input": list(batch), "dimensions": self.dimension}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(
                self._endpoint(),
                data=body,
                headers={
                    "Content-Type": "application/json",
                    # 缺 key 时**先说话**，别让服务端回一个 401 让我们猜
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with ipv4_http.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                vectors, tokens = self._parse(data, len(batch))
                self._record(batch, started, ok=True, tokens=tokens, dims=len(vectors))
                return vectors
            except EmbeddingError as error:
                # 用法错了（没 key、批量超限、返回不合法）**不重试**，但账要记 ——
                # 这一次请求是真的发出去了
                self._record(batch, started, ok=False, error=str(error))
                raise
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:300]
                # 4xx 是用法错了（没 key、批量超限、模型名写错），重试没有意义
                if 400 <= error.code < 500 and error.code != 429:
                    failure = EmbeddingError(f"嵌入请求被拒（HTTP {error.code}）：{detail}")
                    self._record(batch, started, ok=False, error=str(failure))
                    raise failure from error
                last_error = EmbeddingError(f"嵌入请求失败（HTTP {error.code}）：{detail}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
                last_error = EmbeddingError(f"嵌入请求出错：{error}")

            if attempt < self.max_retries:
                time.sleep(1.5 * (attempt + 1))

        failure = last_error or EmbeddingError("嵌入请求失败（没拿到具体原因）")
        # 重试都试完了才记一条失败的 —— 跟大模型那边一个口径：**一次逻辑调用一行**，
        # 里面的重试不各记一行（不然"这次花了多少"会被重试算重）
        self._record(batch, started, ok=False, error=str(failure))
        raise failure

    def _record(
        self,
        batch: Sequence[str],
        started: float,
        *,
        ok: bool,
        tokens: int = 0,
        dims: int = 0,
        error: str = "",
    ) -> None:
        """写一行流水。**记账是旁路**：写不进去只吭一声，绝不带走这次嵌入。"""
        if self.call_log is None:
            return
        logged_prompt = ""
        if self.log_payload:
            logged_prompt = clip(
                "\n".join(f"{index + 1}. {text}" for index, text in enumerate(batch))
            )
        try:
            self.call_log.record(
                CallRecord(
                    purpose=self.purpose,
                    model=self.model,
                    # 嵌入的 token 全在**输入**那一侧（没有"模型写回来的"那半），
                    # 所以记进 prompt_tokens；completion 留 0 是有意的，不是漏了
                    prompt_tokens=tokens,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    ok=ok,
                    error=error,
                    prompt=logged_prompt,
                    # **不存向量**（一条 1024 个浮点数）：这里只说回来几条、几维
                    response="" if not ok else f"{dims} 条向量（{self.dimension} 维）",
                )
            )
        except Exception as e:  # noqa: BLE001 —— 故意的：记账坏了只能忍着
            print(f"[记账失败] 嵌入没受影响，但这次流水没记上：{e}", file=sys.stderr)

    def _parse(self, data: object, expected: int) -> tuple[list[list[float]], int]:
        if not isinstance(data, dict):
            raise EmbeddingError(f"嵌入返回不是对象：{type(data).__name__}")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        rows = data.get("data")
        if not isinstance(rows, list) or not rows:
            raise EmbeddingError(f"嵌入返回里没有 data：{str(data)[:200]}")

        # `index` 是服务端给的顺序，**按它排**而不是信任数组顺序 ——
        # 顺序错了，索引就把 A 的话挂在 B 头上，而且事后完全看不出来
        ordered: dict[int, list[float]] = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("embedding"), list):
                raise EmbeddingError(f"嵌入返回里有一条不是向量：{str(row)[:120]}")
            if "index" in row:
                ordered[int(row["index"])] = [float(v) for v in row["embedding"]]
            else:
                ordered[len(ordered)] = [float(v) for v in row["embedding"]]

        vectors = [ordered[key] for key in sorted(ordered)]
        if len(vectors) != expected:
            raise EmbeddingError(f"要了 {expected} 条向量，回来 {len(vectors)} 条")

        size = len(vectors[0])
        if self._known_dimension and size != self._known_dimension:
            # 同一次跑批里维度还能变？那就是服务端换了东西，赶紧停 —— 混着写进库
            # 只会得到一堆对不上维度的行，而且查询时才炸
            raise EmbeddingError(f"同一批里维度不一致：{self._known_dimension} 和 {size}")
        self._known_dimension = size
        if size != self.dimension:
            raise EmbeddingError(
                f"回来的向量是 {size} 维，配置写的是 {self.dimension} 维 —— "
                f"要么改配置，要么重建向量表（维度写死在表定义里）"
            )

        self.calls += 1
        self.texts += len(vectors)
        tokens = int(usage.get("total_tokens") or 0)
        self.total_tokens += tokens
        return vectors, tokens


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_DIMENSION",
    "DEFAULT_MODEL",
    "MAX_BATCH",
    "DashScopeEmbedding",
]
