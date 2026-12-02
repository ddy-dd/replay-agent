# src/application/dtos/reply_result.py
"""回复建议的输入包与结果。

**为什么要有 ReplyBrief**：拼答案需要的东西散在四个地方（这个人的画像、我自己的
画像、最近这段对话、你给的那句话），而**拿到哪几样**直接决定建议可不可信。
打成一个包，"缺了什么"就能一路带着走 —— 一路提醒、最后写进 prompt 让模型收敛，
而不是到拼 prompt 那一步悄悄消失、模型自己脑补。

结果（ReplyAdvice）和进度信息（提醒、耗时）放 DTO 而不是实体，跟画像那边同一个道理：
这些是执行过程的信息，不属于"一条建议"本身。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from src.application.dtos.serialization import dump_time

from src.domain.entities.chat_message import ChatMessage
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.reply_suggestion import AdviceBasis, Suggestion
from src.domain.entities.user_profile import UserProfile
from src.domain.services.memory import MemorySelection


@dataclass(frozen=True)
class ReplyBrief:
    """回答"这条消息我该怎么回"所需要的全部材料。"""

    asked_for: str = ""        # 你原话里的称呼（原样留着，便于回显）
    contact: str = ""          # 解析到的显示名；没解析到就是你的原话
    session_id: str = ""
    is_group: bool = False
    known: bool = False        # 库里有没有这个人

    profile: ContactProfile | None = None
    user_profile: UserProfile | None = None
    # 我记得的、这个人说过的事（细节）。**画像装不下那些** —— 画像只留几条结论，
    # 一次性的计划、答应过的事、身体上的安排全在这一格里。
    memory: MemorySelection | None = None
    # 这次拿去检索记忆的那句话（`said` + `waiting` + `focus` 拼出来的那个 query）。
    # 报告里跟命中条目摆在一起，才知道"为什么捞回来的是这些"。
    memory_query: str = ""
    context: tuple[ChatMessage, ...] = ()   # 最近的一段对话（当上下文）
    waiting: tuple[ChatMessage, ...] = ()   # 对方在等我回的话
    said: str = ""                          # 要回的那句（你给的，或从 waiting 拼的）
    # 你指定的重点（「帮我回复小红**关于借钱**」里那半截）。空着就是没说 ——
    # 它**不是**要回的那句话，只是"这次别答偏"：既参与记忆检索，也会写进 prompt。
    focus: str = ""
    # 评测回放的历史时刻：有值就表示这次只能看这之前的事。工具查记忆也得守这条线。
    replay_before: datetime | None = None

    basis: AdviceBasis = AdviceBasis.NONE
    candidates: tuple[str, ...] = ()        # 名字有歧义时的候选，要你自己选
    blocked_reason: str = ""                # 非空 = 这条路走不通
    warnings: tuple[str, ...] = field(default=())

    @property
    def needs_clarification(self) -> bool:
        """名字撞车了。**宁可问一句，也别猜错人** —— 建议发错人是要出事的。"""
        return bool(self.candidates)

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_reason)

    @property
    def ready(self) -> bool:
        """材料齐不齐 —— 齐了才值得花一次模型调用。"""
        return not self.blocked and not self.needs_clarification


@dataclass(frozen=True)
class ToolTrace:
    """模型自己发起的一次工具调用（这一版只有 `search_memory`）。

    留的是**经过**：第几轮、拿什么查、回来几条、花了多久、有没有出错。

    **`items` 是例外**（2026-10-22 加）：以前只留条数，于是"这条结论是怎么来的、
    原文是哪几句"在后台看不出来。现在把工具回的那几条原样留着（`rag` = RAG 检索
    回来的旧事，下面可能挂着 `quotes` = 它的聊天原文），页面才摆得出这个分别。
    """

    round: int
    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    returned: int = 0
    elapsed_ms: int = 0
    error: str = ""
    note: str = ""
    items: tuple[dict, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)

    def to_detail(self) -> dict[str, object]:
        return {
            "round": self.round,
            "name": self.name,
            "arguments": self.arguments,
            "returned": self.returned,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "note": self.note,
            "counts": dict(self.counts),
            "items": list(self.items),
        }


@dataclass(frozen=True)
class ModelTrace:
    """模型的一次调用 —— 后台「调用链」按这个顺序摆。

    只记**怎么叫的**（第几轮、带没带工具、要不要 JSON、花了多久），不记 prompt /
    响应原文 —— 那些在 `llm_call` 里，页面按时间窗对得上，不必再存一份。
    """

    round: int
    final: bool = False          # 这一轮是不是最后交答案的那一轮
    tools_offered: bool = False  # 这一轮有没有把 search_memory 递过去
    json_mode: bool = False      # 有没有要求只回 JSON
    elapsed_ms: int = 0
    tool_calls: int = 0          # 它这一轮要查几次记忆
    note: str = ""

    def to_detail(self) -> dict[str, object]:
        return {
            "round": self.round,
            "final": self.final,
            "tools_offered": self.tools_offered,
            "json_mode": self.json_mode,
            "elapsed_ms": self.elapsed_ms,
            "tool_calls": self.tool_calls,
            "note": self.note,
        }


@dataclass(frozen=True)
class ReplyDraft:
    """模型这一轮交回来的东西 —— 未加工的，还没跟材料对上。

    `refusal` 是**对某个说法的否决**：这个说法会伤人、或者照做就是越界时，
    模型说明为什么不能这么发、换个方向该怎么说。它**不**等于"这句不该代笔" ——
    认错、表白、拒绝人、谈钱、摊牌都照常写。有它的时候通常还有替代候选。
    """

    suggestions: tuple[Suggestion, ...] = ()
    refusal: str = ""
    tool_calls: tuple[ToolTrace, ...] = ()
    model_calls: tuple[ModelTrace, ...] = ()
    # 实现层的提醒（比如"这家模型不支持工具，退回了普通问答"）—— 会跟着进 warnings
    warnings: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.suggestions and not self.refusal


@dataclass(frozen=True)
class ReplyAdvice:
    """一次"我该怎么回"的结果。"""

    brief: ReplyBrief
    suggestions: tuple[Suggestion, ...] = ()
    basis: AdviceBasis = AdviceBasis.NONE
    refusal: str = ""          # 非空 = 这个说法不能这么发，原因在这里（通常还有替代）
    model: str = ""
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = field(default=())
    tool_calls: tuple[ToolTrace, ...] = ()
    model_calls: tuple[ModelTrace, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.suggestions)

    @property
    def declined(self) -> bool:
        """有否决说明（可能同时还给了替代候选）—— 名字沿用旧的，看的是"有没有交代"。"""
        return bool(self.refusal)

    def to_detail(self) -> dict[str, object]:
        """一次"我该怎么回"留给 `job_run` 的那份（任务流水 + 页面上那一轮）。

        **字段清单写在这里、跟 `ReplyAdvice` 挨着**：命令行写进库的和页面上看到的
        必须是同一份，两处各拼一遍迟早分叉（一处加了字段另一处没有，还不报错）。

        **不写整份 advice**：`brief` 里带着这个人的画像、我的画像、还有一整段上下文
        —— 那些是**材料**，库别处都有（画像有版本表、对话有消息表），存进来只会让
        这一行在 sqlite3 里糊得没法看（跟 daily 那边摘掉 profile 一个道理）。

        **记忆条目是例外**：上下文/等待只留条数、画像只留版本号，但这次从向量库里
        捞出来的旧事和分数要原样留下 —— 不然后台只看得见"嵌了一条 1024 维向量"，
        看不见"到底捞到了什么"，答成什么样就无从核对。

        留下的是**这一轮的经过**：问了谁的哪句话、材料齐不齐（有没有画像、用的哪一版、
        带了哪些旧事）、模型给了什么、以及没给成的时候为什么。
        """
        brief = self.brief
        return {
            "asked_for": brief.asked_for,
            "contact": brief.contact,
            "session_id": brief.session_id,
            "is_group": brief.is_group,
            "known": brief.known,
            "said": brief.said,
            "focus": brief.focus,
            # 值给机器看、标签给人看：那句人话住在 `AdviceBasis.label` 里，页面上
            # 再写一份就是两套口径（改了一处另一处不会跟着变）
            "basis": brief.basis.value,
            "basis_label": brief.basis.label,
            "suggestions": [{"text": s.text, "why": s.why} for s in self.suggestions],
            "refusal": self.refusal,
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "warnings": list(self.warnings),
            # 模型自己查了几次记忆 —— 工具没被调用就是空表（不是"查了没结果"）
            "tool_calls": [call.to_detail() for call in self.tool_calls],
            # 这一轮模型被叫了几次、每次带没带工具 —— 后台按顺序摆「调用链」
            "model_calls": [call.to_detail() for call in self.model_calls],
            "blocked_reason": brief.blocked_reason,
            "candidates": list(brief.candidates),
            # 这次从记忆里带了哪些旧事、各自多少分 —— 后台要能看见"向量里捞到了什么"，
            # 不是只看到"嵌了 1 条向量（1024 维）"。
            "memory": _memory_detail(brief.memory, brief.memory_query),
            # 材料齐不齐：只留条数和版本号，正文不进这里（见上面）
            "waiting": len(brief.waiting),
            "context": len(brief.context),
            "profile_version": brief.profile.version if brief.profile is not None else 0,
            "user_profile_version": (
                brief.user_profile.version if brief.user_profile is not None else 0
            ),
        }


def _memory_detail(
    memory: MemorySelection | None, query: str
) -> dict[str, object] | None:
    """这次带进来的记忆，原样给后台看。

    `score` 只有向量检索那一路有；按时间全带是 **None（不是 0）** —— 没算分。
    条目正文进 detail 是有意的：它就是这个人在聊天里说过的事，本来就要给模型看，
    不给后台看反而让"为什么答成这样"查不出来（画像正文仍然不进，那个有版本表）。
    """
    if memory is None:
        return None
    return {
        "mode": memory.mode.value,          # recall = 按这句话检索；all = 按时间全带
        "query": query,
        "total": memory.total,               # 这个人的记忆一共多少条
        "indexed": memory.indexed,           # 索引里有多少条（只有检索那路数得出来）
        "chars": memory.chars,
        "dropped": memory.dropped,
        "items": [
            {
                "statement": item.statement,
                "fact_id": item.fact_id,
                "category": item.category,
                "observed_at": dump_time(item.observed_at) if item.observed_at else "",
                "score": item.score,
            }
            for item in memory.items
        ],
    }


__all__ = ["ModelTrace", "ReplyAdvice", "ReplyBrief", "ReplyDraft", "ToolTrace"]
