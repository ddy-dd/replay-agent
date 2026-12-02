# src/domain/services/text_search.py
"""按关键词找东西的那套切词 —— **事实表和聊天原话都用它**。

中文没有空格，只能"整段 + 两字切片"地切；长词优先（排序里权重更高，也更具体）。

**只留这一份**（2026-10-22 从 `contact_query._query_terms` 抽出来）：两处各写一份，
改了这边忘了那边，就会出现"同一个词，查事实查得到、查原话查不到" —— 那种事查起来
极费劲，因为两边的代码看着都对。
"""

from __future__ import annotations

import re


def query_terms(query: str) -> list[str]:
    """把一句问话切成能对得上的词：整段 + 两字切片。空查询返回空表。

    **不砍词表**：两个调用方（事实检索、出处原文那一路）都按"命中词的字符数"打分，
    多带几个短词不会把结果带偏，砍掉反而会漏（2026-11-02：原来这里有个从没被用过的
    `MAX_TERMS` 和一个"最多 8 个词"的说明，跟实现对不上，删了）。

    **单字查询要留**（2026-11-02 修）：「妈」「钱」这类整句只有一个字的问法，
    以前切完是空表 —— `search_facts` 于是对整个字面零命中，明明库里就有。

    **排序要定死**（2026-10-23）：只按长度排的话，同长度的词谁在前由集合的迭代顺序
    决定，而它跟着进程的字符串哈希种子变 —— 同一个问句换个进程就切出不同的顺序，
    检索结果跟着变。评测回放、重跑排查都要"同一句话查出来一样"，所以长度之外再按
    字典序排（`key=(-len, term)`）。
    """
    chunks = [chunk for chunk in re.split(r"[^\w]+", (query or "").casefold()) if chunk]
    terms: set[str] = set()
    for chunk in chunks:
        if len(chunk) < 2:
            continue
        terms.add(chunk)
        terms.update(chunk[index:index + 2] for index in range(len(chunk) - 1))
    if not terms:
        # 整句没有一个两字以上的块（「妈」/「钱」）：把单字带上，别返回空表
        terms.update(chunks)
    return sorted(terms, key=lambda term: (-len(term), term))


def score_text(text: str, terms: list[str]) -> int:
    """这段文字命中了几个字 —— 词越长权重越高（`len(term)`）。"""
    folded = (text or "").casefold()
    return sum(len(term) for term in terms if term in folded)


__all__ = ["query_terms", "score_text"]
