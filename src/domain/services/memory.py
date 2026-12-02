# src/domain/services/memory.py
"""细节记忆 —— 怎么挑、怎么摆，两条路，全是数得出来的。

要记的东西很具体：**这个人在聊天里说过、而画像记不住的那些琐事**（突然的想法、
计划、答应过的事、身体上的安排）。它们本来就在库里（`profile_fact`），
这一格只管"这次带哪些进 prompt"。

两条路，看有没有配嵌入：

    RECALL  配了 → 按当前这句话检索 top-k（向量库那头按人分区找）
    ALL     没配 → 按时间全塞，装不下就砍最旧的（**第一条永远留下**，
                   否则一条超长的能把整块砍空，prompt 反而一点信息都没有）

上限（`MAX_MEMORY_CHARS` / `MAX_MEMORY_ITEMS`）两条路共用，说得出"砍了几条"。

**索引可能比事实旧**（灌库是手动的一步）：`MemorySelection.stale` 数得出差多少条，
说出来的责任在上面那两层 —— 不说的话，"索引里没有"会被当成"没发生过"。

**这里不判"过期 / 了结 / 归档"** —— 那种门槛是拍脑袋发明的规矩（用户原话：
"事件扔进 rag 带个时间戳就好了"）。每条都带时间戳摆出来，新旧让模型自己看。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from src.domain.entities.fact import Fact

# 上限留了很大余量：现在最多的一个人是 53 条 / 1,017 字。
# 真碰到线了，说明该配嵌入走检索了。
MAX_MEMORY_CHARS = 4000
MAX_MEMORY_ITEMS = 50
# 一条结论**最多挂几条聊天原文** —— 只管"抽取时没说哪几条、只能在一整段里现挑"
# 那条路（2026-10-23 用户明确：**指名的那几条全部留下，一条不砍**）。写在这儿是
# 因为两头都要用，各写一个数就会出现"存了 5 条、只回 3 条"这种对不上的事。
MAX_QUOTES = 3


class MemoryMode(str, Enum):
    """这次带进去的记忆是怎么挑出来的 —— 报告里要说清，两种的"新不新全"不一样。"""

    ALL = "all"          # 按时间全带（没配嵌入）
    RECALL = "recall"    # 按当前这句话检索（配了嵌入）


@dataclass(frozen=True)
class MemoryItem:
    """一条记忆。

    **故意不绑在哪个实体上**：全塞那条路的数据来自 `Fact`，检索那条路来自向量库的
    payload —— 两条路产出的东西得能摆进同一块 prompt。至于 category 这类字段，
    摆进 prompt 时**不展示**（只有日期和内容），留着是为了报告和排查。
    """

    statement: str
    observed_at: datetime | None = None
    fact_id: str = ""
    category: str = ""
    # 检索那条路才有（余弦相似度）；全塞 / 关键词那条路是 None —— 别把"没算分"写成 0。
    score: float | None = None

    @classmethod
    def from_fact(cls, fact: Fact) -> "MemoryItem":
        return cls(
            statement=fact.statement,
            observed_at=fact.observed_at,
            fact_id=fact.fact_id,
            category=fact.category.value,
        )


@dataclass(frozen=True)
class MemorySelection:
    """这次带进去的记忆，以及"一共多少、砍了几条、走哪条路"。"""

    items: tuple[MemoryItem, ...] = ()
    total: int = 0                                  # 这个人的记忆一共多少条
    chars: int = 0                                  # 带进去的字数
    mode: MemoryMode = MemoryMode.ALL
    indexed: int = 0                                # 索引里有多少条（只有检索那条路数得出来）

    @property
    def dropped(self) -> int:
        return max(self.total - len(self.items), 0)

    @property
    def stale(self) -> int:
        """索引跟事实差了多少条（0 = 对得上）。

        **这是检索那条路特有的坑**：灌库是手动的一步，抽了新事实而没重灌，索引就
        比事实少 —— 那时候检索出来的只是"索引里有的那些"，而模型会把它当成"全部"。
        反过来（事实被删了、索引还留着）更糟：可能捞出一条**已经不在了**的事。
        两个方向都得说出来，所以这里给的是有符号的差，让上层决定怎么说。

        全塞那条路跟索引没关系，永远是 0。
        """
        if self.mode is not MemoryMode.RECALL:
            return 0
        return self.total - self.indexed

    def describe(self) -> str:
        """给报告用的一句话 —— 走哪条路、砍没砍、索引对不对得上，都得说出来。"""
        if self.total == 0:
            return "（还没记下过这个人的事）"
        how = "按这句话检索" if self.mode is MemoryMode.RECALL else "按时间全带"
        text = f"{how} {len(self.items)} 条（共 {self.total} 条，{self.chars} 字）"
        if self.mode is MemoryMode.ALL and self.dropped:
            text += f"；更早的 {self.dropped} 条没带"
        if self.stale > 0:
            text += f"；索引里只灌了 {self.indexed} 条，得重灌一次才对得齐"
        elif self.stale < 0:
            text += f"；索引里有 {-self.stale} 条已经不在了，也得重灌一次"
        return text


def select_memories(
    facts: Sequence[Fact],
    *,
    total: int | None = None,
    max_items: int = MAX_MEMORY_ITEMS,
    max_chars: int = MAX_MEMORY_CHARS,
) -> MemorySelection:
    """全塞那条路：`facts` 必须**已经按时间倒序**（最新的在前）—— 排序是取用方的事。"""
    items: list[MemoryItem] = []
    chars = 0
    for fact in facts:
        item = MemoryItem.from_fact(fact)
        # items 非空才判上限：第一条无条件要，不然一条超长的能把整块砍没
        if items and (len(items) >= max_items or chars + len(item.statement) > max_chars):
            break
        items.append(item)
        chars += len(item.statement)
    return MemorySelection(
        items=tuple(items),
        total=total if total is not None else len(facts),
        chars=chars,
        mode=MemoryMode.ALL,
    )


def recalled_memories(
    items: Sequence[MemoryItem],
    *,
    total: int,
    max_chars: int = MAX_MEMORY_CHARS,
    indexed: int = 0,
) -> MemorySelection:
    """检索那条路：**已经是按相关度排好的**，这里只按字数截一遍（第一条照样留下）。"""
    kept: list[MemoryItem] = []
    chars = 0
    for item in items:
        if kept and chars + len(item.statement) > max_chars:
            break
        kept.append(item)
        chars += len(item.statement)
    return MemorySelection(items=tuple(kept), total=max(total, len(kept)), chars=chars,
                           mode=MemoryMode.RECALL, indexed=indexed)


__all__ = [
    "MAX_MEMORY_CHARS",
    "MAX_MEMORY_ITEMS",
    "MemoryItem",
    "MemoryMode",
    "MemorySelection",
    "recalled_memories",
    "select_memories",
]
