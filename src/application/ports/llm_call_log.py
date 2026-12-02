# src/application/ports/llm_call_log.py
"""每次模型调用的流水账 —— 落库，给后台管理看。

**为什么要有这一份**：客户端上的 `prompt_tokens` 这些只是内存计数器，一轮跑完
`render_usage` 打一行就没了。要回答"钱花在哪了、这个人为啥花了这么多、刚才那次
到底喂进去了什么"，得每次调用**单独一行**存下来。

两条硬规矩：

1. **记账是旁路，绝不能让调用失败**。写日志抛异常，调用方照样得拿到结果 ——
   所以客户端那边统一 try/except 吞掉。宁可丢一行账，不可丢一次回复。
2. **写在端口上、由组合根注入**，不是在客户端里直接连数据库。测试要的是"这次
   调用记了什么"，不是"库里多了几行"。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

# 原文各留多少字。**0 = 不截，全文留着** —— 后台要看的就是"模型那一刻到底看到了什么"，
# 截掉的正好是最容易出问题的尾部（最近对话、要回的那句话、重点）。
# 想重新限制就把它调成正数；库会涨，但换来的是一眼能核对。
PAYLOAD_LIMIT = 0

# purpose 里 `xxx:user` / `xxx:reply` 带的是"这不是某个人"，不是人名
# （`compose:user` 说的是我自己的画像，`judge:reply` 是裁判）。**认人时按保留字处理**：
# 归人头（`CallRecord.contact`）和按人筛（`LlmCallLog.recent(contact=…)`）都得
# 走同一份名单 —— 不然会出现"归到公共桶里的调用，用某个名字却能筛出来"，
# 页面上两个地方对不上，还查不出为什么。
#
# **新加一个"公共用途"就往这个名单里加一个词**（2026-10-22 补的四个都是这么来的）：
#   preference —— `travel:preference`（旅游 brief 那次归纳，不属于任何联系人）
#   memory     —— `embed:memory`（记忆那条链的嵌入：检索 + 灌库）
#   travel     —— `embed:travel`（旅游那五条问法的嵌入）
# 忘了加会怎样：那笔调用会被当成人名挂到联系人页上，看着像有个叫 "travel" 的人。
CONTACT_SENTINELS: tuple[str, ...] = (
    "user", "reply", "preference", "memory", "travel",
    # 2026-10-23 接旅游排行程时补的：`travel:plan` / `travel:repair`
    # （那两张注释上写着"接上时也要加"，这就是那次）
    "plan", "repair",
    # 2026-10-23 接高德时补的：`map:<工具名>`。**每一个都要在这儿有名字** ——
    # 少一个，后台的联系人页上就会多出一个叫 "geocode" 的人。
    "geocode", "search_poi", "plan_route", "weather",
    "search_detail", "around_search", "regeocode",
    # `route` —— 入口那一档读句（判链 + 认人）那一次调用。
    "route",
    # `map:handshake` —— MCP 握手那一趟（一轮一次）。它不是工具调用，但也是一次出网，
    # 记账口径一致：一次请求一行。
    "handshake",
)
# （对答索引那条 `build_rag_stack` 现在用的是**本地哈希占位嵌入**：不花钱、也不记账，
#   所以还没有 `embed:rag` 这个词；等它换成真嵌入再加。）


def clip(text: str, limit: int = PAYLOAD_LIMIT) -> str:
    """留前 limit 个字；`limit <= 0` 表示**不截，全文返回**。

    真要截的时候，末尾会写清楚**原文有多长** —— 不然界面上分不出
    "模型就写了这么多"和"我们只存了这么多"，调试时会照着一个被截断的 prompt
    找半天问题。默认 0（全留），后台能看到完整原文。
    """
    text = text or ""
    if limit <= 0 or len(text) <= limit:
        return text
    return f"{text[:limit]}\n……（原文共 {len(text)} 字，这里只留了前 {limit} 字）"


@dataclass(frozen=True)
class CallRecord:
    """一次模型调用。purpose 是现成的人话（`extract:妈妈` / `reply:阿文`）。"""

    purpose: str
    model: str
    at: datetime | None = None          # 不填就由记账的那边盖时间戳
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0           # prompt 里命中前缀缓存的部分
    cache_miss_tokens: int = 0          # 真正要花钱的那部分
    elapsed_ms: int = 0
    ok: bool = True
    error: str = ""
    prompt: str = ""                    # 原文（默认全留；只有调大 clip 的限制才会截）
    response: str = ""

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def contact(self) -> str:
        """这次调用是替谁跑的（`extract:妈妈` → `妈妈`）。

        **第二段才是人，后面的段都是修饰**（`#turn2` / `:tool1`）——
        2026-10-23 改的：以前把 `reply:妈妈:tool1` 整段当成名字，于是"按人筛"
        （SQL 那边认的是 `%:名字:%`）和"按人归类"（这里）口径不一致，页面上
        同一个人会裂成好几个。写工具循环的那一版一定要记住这条。

        **这是一种约定、不是保证**，所以认不出来就返回空：宁可归到"公共"那一堆，
        也别硬塞给某个联系人（`compose:user` 说的是我自己的画像，`judge:reply`
        的 purpose 里根本没带人）。
        """
        # `#` 后面挂的是轮次（`reply:妈妈#turn2`），先摘掉再认第二段
        parts = self.purpose.split("#")[0].split(":")
        tail = parts[1].strip() if len(parts) > 1 else ""
        return "" if tail in ("", *CONTACT_SENTINELS) else tail


@dataclass(frozen=True)
class CallStat:
    """按用途（purpose）归一堆的账。"""

    purpose: str
    calls: int = 0
    failed: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def hit_rate(self) -> float:
        """命中率**只作参考，不是指标**：天花板就五十几个点，提满也省不下几个钱，
        真正的账是"未命中的原始 token"。别拿它当 KPI（见 usage.py 同一句话）。"""
        total = self.cache_hit_tokens + self.cache_miss_tokens
        return self.cache_hit_tokens / total if total else 0.0


class LlmCallLog(Protocol):
    """流水账的读写口。写的是客户端（每次调用），读的是后台管理。

    `since` / `until` 是**闭区间**的时间窗（两头都算）。一轮任务就是用它框出
    "这一轮调用了哪些"：任务是先落开始、跑完再补结尾的（见 `job_run_log.py`），
    那段时间里的调用就是这一轮的。只给 `since` 会把下一轮的也算进来 —— 少了
    `until`，"这轮花了多少"就只能是估计。

    **闭区间能这么用，靠的是两边都精确到毫秒**（`llm_call.at` 和 `job_run` 那两列）。
    挨着的两轮，`A.finished_at < B.started_at` 是真的先后关系，所以每一笔调用只落在
    一头的窗里；只到秒就做不到了 —— 两轮的边界落在同一秒里时，那一秒的调用两边都
    算得上，也分不出来。毫秒下还剩的唯一巧合是"某笔调用跟 A 的结尾、B 的开头撞在
    同一毫秒"，那要两轮在同一毫秒里交接。

    实现见 `infrastructure/persistence/call_log_impl.py`（`SqliteCallLog`）。
    """

    def record(self, call: CallRecord) -> None: ...

    def available(self) -> bool:
        """这个库到底有没有流水账（一次模型调用都没记过时是没有的）。

        后台管理要如实说这件事：否则页面上"0 次调用"既可能是真没跑过，
        也可能是流水账还没建起来，看着一样、意思完全不同。
        """
        ...

    def recent(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        purpose_prefix: str = "",
        contact: str = "",
        since: datetime | None = None,
        until: datetime | None = None,
        only_failed: bool = False,
    ) -> list[CallRecord]: ...

    def summary(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> list[CallStat]:
        """按用途分账。筛选条件跟 `recent` 一致 ——

        页面上那张"按用途分账"的卡就摆在筛过的列表旁边，两处口径不一样的话，
        它会显示一堆列表里根本没有的行。
        """
        ...

    def by_day(
        self,
        *,
        days: int = 7,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> list[tuple[str, int, int]]:
        """(哪天, 调用次数, 总 token)，从旧到新。筛选条件跟列表同一套。"""
        ...

    def count(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> int:
        """跟 `recent` 同一套筛选，只数条数（翻页要知道"共几条"）。"""
        ...


__all__ = ["CONTACT_SENTINELS", "PAYLOAD_LIMIT", "CallRecord", "CallStat", "LlmCallLog", "clip"]
