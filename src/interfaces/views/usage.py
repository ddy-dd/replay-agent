# src/interfaces/views/usage.py
"""`[用量]` 行的渲染 —— 三个入口（profile_cli / reply_cli / daily）共用一份。

为什么单独拎出来：同一个数在三个地方各写一遍，迟早写歪（已经是三份 `stack.tokens`
了）。这里是唯一说明"这几个数什么意思"的地方。

**别把命中率当 KPI。** 缓存命中的 token 只是便宜（约全价的 1/4 ~ 1/10），
真正的钱在"未命中的原始 token"上。所以这行把命中/未命中并排摆出来，
是让人看清楚**钱花在哪一类调用上**，不是去追一个百分比。真话是：
命中率从 33% 提到天花板 54%，省下的也不到 5% 的钱。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol


class _Counted(Protocol):
    """这行只认这几个数 —— 任何记得住调用和 token 的客户端都行。

    实现见 `infrastructure/adapters/llm/llm_adapter.py`（`OpenAiCompatibleLlmClient`）——
    目前 `render_usage` 传进来的只有它。
    """

    calls: int
    prompt_tokens: int
    completion_tokens: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    cache_reported: bool


def render_usage(clients: Iterable[_Counted]) -> str:
    """一次都没调过就返回空串 —— 不打一行全是 0 的废话。"""
    counted = tuple(clients)
    calls = sum(c.calls for c in counted)
    if not calls:
        return ""

    prompt = sum(c.prompt_tokens for c in counted)
    completion = sum(c.completion_tokens for c in counted)
    line = f"[用量] 模型调用 {calls} 次，输入 {prompt}"
    if any(c.cache_reported for c in counted):
        # 注意口径：prompt_tokens **含**命中部分，两个数不是并列的两笔账。
        hit = sum(c.cache_hit_tokens for c in counted)
        miss = sum(c.cache_miss_tokens for c in counted)
        share = f"，命中 {hit / (hit + miss):.0%}" if hit + miss else ""
        line += f"（缓存命中 {hit} / 未命中 {miss}{share}）"
    else:
        line += "（这家接口不报缓存）"
    return line + f"，输出 {completion}"
