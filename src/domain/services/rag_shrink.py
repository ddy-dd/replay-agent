# src/domain/services/rag_shrink.py
"""缩索引的策略 —— **这一格用户还没定，所以先摆候选，不设默认。**

用户原话是"冷了缩索引，不全清"。"缩"已经定了，"缩到哪儿"没定。所以这里不是
一个策略，是一排策略，参数都在 `CANDIDATES` 里，谁顺眼选谁；将来要加第四种，
写一个类挂进去就行，判定那边（`rag_lifecycle`）一个字都不用改。

**候选之间是真的不一样，不是参数微调**，三种各有各的偏向：

    KeepRecentMonths    按**时间**留   —— 留最近的，简单、可解释，但可能把"最热那段"丢掉
    KeepRecentTokens    按**体量**留   —— 索引大小有硬上界，最省成本
    KeepHottestPeriods  按**热度**留   —— 留最聊得来的那几段，最贴 RAG 的用途

**三种都不是"全清"**：任何一种都至少留住最近的那一段。

还有一条无论选哪种都成立的规矩：**缩索引只动向量索引**。消息、事实、画像
一条都不能动 —— 索引是**派生数据**，删了应该像删缓存一样无所谓，随时能从
本地消息原样重建。所以缩之前不需要备份，缩错了重跑一遍就好。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date

from src.domain.entities.contact_heat import WEEK, HeatSeries, HeatWindow

WEEKS_PER_MONTH = 52.14 / 12


@dataclass(frozen=True)
class ShrinkPlan:
    """一次"缩"的结果：留哪些周、留多少、丢多少。

    带具体数字是为了能拿出来比 —— 光说"缩一下"没法判断缩得对不对。
    """

    policy: str
    kept_starts: tuple[date, ...]
    kept_tokens: int
    dropped_tokens: int
    note: str


class ShrinkPolicy(ABC):
    """缩索引策略。输入周热度序列，输出"留哪几周"。"""

    name: str = "unnamed"

    @abstractmethod
    def select(self, series: HeatSeries) -> tuple[tuple[date, ...], str]:
        """返回（保留的周起点, 一句话说明）。"""

    def plan(self, series: HeatSeries) -> ShrinkPlan:
        kept, note = self.select(series)
        kept_set = set(kept)
        kept_tokens = sum(w.tokens for w in series.windows if w.start in kept_set)
        all_tokens = series.total_tokens()
        return ShrinkPlan(
            policy=self.name,
            kept_starts=tuple(sorted(kept_set)),
            kept_tokens=kept_tokens,
            dropped_tokens=all_tokens - kept_tokens,
            note=note,
        )


@dataclass(frozen=True)
class KeepRecentMonths(ShrinkPolicy):
    """按时间留：保住最近 N 个月。最简单、最好跟人解释。"""

    months: float = 3.0
    name: str = "留最近 3 个月"

    def select(self, series: HeatSeries) -> tuple[tuple[date, ...], str]:
        count = max(1, round(self.months * WEEKS_PER_MONTH))
        kept = series.windows[-count:]
        return tuple(w.start for w in kept), f"保留最近 {count} 周（≈{self.months:g} 个月）"


@dataclass(frozen=True)
class KeepRecentTokens(ShrinkPolicy):
    """按体量留：从最新往回攒，攒够预算就停。

    索引大小有**硬上界** —— 不管这人历史多长，缩完就是这么多。
    最省成本，也最不需要解释（"索引不超过 N tok"）。
    """

    budget_tokens: int = 30_000
    name: str = "留最近 30k tok"

    def select(self, series: HeatSeries) -> tuple[tuple[date, ...], str]:
        kept: list[HeatWindow] = []
        used = 0
        for window in reversed(series.windows):
            kept.append(window)
            used += window.tokens
            if used >= self.budget_tokens:
                break
        return tuple(w.start for w in kept), f"从最新往回攒到 {self.budget_tokens} tok（实际 {used}）"


@dataclass(frozen=True)
class KeepHottestPeriods(ShrinkPolicy):
    """按热度留：留聊得最多的那几段。

    最贴 RAG 的用途 —— 你要的是"从过往记录里找合适的回复语句"，
    那冷清的那几个月的对话本来就没什么参考价值，留最热的那几段最划算。

    代价是**保留的周在时间上不连续**。对"检索"这件事无所谓（检索本来就是个查表），
    但如果将来要按时间顺序回放上下文就不合适 —— 这点得先知道。
    """

    periods: int = 4
    name: str = "留最热的 4 段"

    def select(self, series: HeatSeries) -> tuple[tuple[date, ...], str]:
        ranked = sorted(series.windows, key=lambda w: (-w.tokens, w.start))
        kept = ranked[: max(1, self.periods)]
        return tuple(w.start for w in kept), (
            f"按 tok 排序取前 {self.periods} 段（时间上不连续，检索无所谓，回放有影响）"
        )


# 用户还没定。默认 **不自动缩** —— 判定会说"该缩了"，但除非显式指定策略，
# 索引一个字都不动。宁可先只报告不动手。
CANDIDATES: tuple[ShrinkPolicy, ...] = (
    KeepRecentMonths(),
    KeepRecentTokens(),
    KeepHottestPeriods(),
)

DEFAULT_POLICY: ShrinkPolicy | None = None


def compare(series: HeatSeries, policies: tuple[ShrinkPolicy, ...] = CANDIDATES) -> list[ShrinkPlan]:
    """同一份热度数据，几个候选并排跑一遍 —— 这就是"以后再说"的素材。"""
    return [policy.plan(series) for policy in policies]


__all__ = [
    "CANDIDATES",
    "DEFAULT_POLICY",
    "KeepHottestPeriods",
    "KeepRecentMonths",
    "KeepRecentTokens",
    "ShrinkPlan",
    "ShrinkPolicy",
    "WEEK",
    "compare",
]
