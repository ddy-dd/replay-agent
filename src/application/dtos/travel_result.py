# src/application/dtos/travel_result.py
"""旅游偏好 brief 的材料包和结果。

**为什么材料要单独打一个包**（`TravelEvidenceSet`）：证据只有两个来路 —— 这个人的
旧事、以及你发给 bot 的那句话 —— 而"这次捞到了什么"直接决定 brief 可不可信。打成
一个包，"哪一路空着"就能一路带着走，而不是到拼 prompt 那一步悄悄消失。

**为什么每条证据都带 `who` 和日期**：brief 的要求是「TA / 我 / 共同」分开、每条说得出
出处。这两样只有在证据这一层留住，到结果那层才分得开 —— 结果那层再回头去查，就晚了。

**三档不许合并**（`KNOWN` / `INFERRED` / `UNKNOWN`）：合并就等于把猜的说成 TA 说的。
反过来也不设硬门槛 —— 新联系人不配因为有意见、口误也常有，"必须有原文才准写"会把
这两种全挡在外面（那是发明出来的规矩，不是用户要的）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# ---- 证据从哪来（写死三个值，报告和 prompt 里用同一个词）----
SOURCE_FACT = "fact"        # 旧事：RAG 检索出来的一条事实
SOURCE_MESSAGE = "message"  # 聊天原话：按旅游词扫出来的
SOURCE_REQUEST = "request"  # 你发给 bot 的那句话

# ---- 这条说的是谁（跟画像那边的 subject 一个口径）----
WHO_CONTACT = "contact"     # TA
WHO_USER = "user"           # 我
WHO_BOTH = "both"           # 两人共同的安排

# ---- 结论有多硬 ----
KNOWN = "known"          # 明说过
INFERRED = "inferred"    # 合理推测（说出来时要标「猜的」）
UNKNOWN = "unknown"      # 没依据

# 目的地是"想去"还是"想躲开"（"别去太冷的"就是 avoid）
WANT = "want"
AVOID = "avoid"


@dataclass(frozen=True)
class TravelEvidence:
    """一条证据。原文 + 谁说的 + 什么时候 + 从哪来。"""

    source: str
    text: str
    when: datetime | None = None
    who: str = WHO_CONTACT
    ref: str = ""              # fact_id / message_id；你手给的那句是空
    # 只有向量那一路有分数；关键词那一路是 None —— **别把"没算分"写成 0**
    score: float | None = None

    @property
    def date(self) -> str:
        return self.when.strftime("%Y-%m-%d") if self.when else "（没日期）"

    def to_detail(self) -> dict[str, object]:
        return {
            "source": self.source,
            "who": self.who,
            "date": self.date,
            "text": self.text,
            "ref": self.ref,
            "score": self.score,
        }


@dataclass(frozen=True)
class TravelEvidenceSet:
    """攒齐的原材料 —— `TravelPreferenceUseCase.gather()` 的产物。

    `--evidence-only` 打的就是这一份：**不花钱、不调模型**，先看捞得对不对。
    """

    asked_for: str = ""        # 你原话里的称呼（原样留着，便于回显）
    contact: str = ""          # 解析到的显示名；没解析到就是你的原话
    session_id: str = ""
    known: bool = False        # 库里有没有这个人
    request: str = ""          # 你发给 bot 的那句话（B）
    days: int = 0              # 往前看多少天
    items: tuple[TravelEvidence, ...] = ()

    facts_total: int = 0       # 这个人的事实一共多少条
    facts_indexed: int = 0     # 索引里灌了多少条（对不上要说出来）
    scanned: int = 0           # 扫了多少条聊天原话
    retrieval: str = ""        # "向量" / "关键词" —— 这一次走的是哪条路

    candidates: tuple[str, ...] = ()   # 名字有歧义时的候选，要你自己选
    blocked_reason: str = ""           # 非空 = 这条路走不通
    warnings: tuple[str, ...] = field(default=())

    @property
    def needs_clarification(self) -> bool:
        """名字撞车了。**宁可问一句，也别猜错人。**"""
        return bool(self.candidates)

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_reason)

    @property
    def contact_items(self) -> tuple[TravelEvidence, ...]:
        """这个人的旧事（不含你发给 bot 的那句话）。"""
        return tuple(item for item in self.items if item.source != SOURCE_REQUEST)

    @property
    def ready(self) -> bool:
        """有东西可归纳才值得花那一次模型调用。"""
        return not self.blocked and not self.needs_clarification

    def to_detail(self) -> dict[str, object]:
        return {
            "asked_for": self.asked_for,
            "contact": self.contact,
            "session_id": self.session_id,
            "known": self.known,
            "request": self.request,
            "days": self.days,
            "retrieval": self.retrieval,
            "scanned": self.scanned,
            "facts_total": self.facts_total,
            "facts_indexed": self.facts_indexed,
            "evidence": [item.to_detail() for item in self.items],
            # 这三个**必须存**（2026-10-22 补）：不存的话，后台只能看到"材料 0 条"，
            # 看不出是"这个人没聊过"还是"名字撞车/库里没这个人"。命令行上是打在
            # stderr 的，滚了就没了 —— 而流水那一行是要回头查的。
            "blocked_reason": self.blocked_reason,
            "candidates": list(self.candidates),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class TravelDestination:
    """一个可能的目的地。

    **不要求原文里出现城市名**：只说到「海边」「暖和点」就照原样写这个说法，
    标 `inferred`（写明是猜的）；明说过城市的标 `known` 并带出处。
    """

    name: str
    polarity: str = WANT
    who: str = WHO_CONTACT
    confidence: str = INFERRED
    evidence: tuple[str, ...] = ()   # 引用的原文/日期片段，用来核对
    note: str = ""

    def line(self) -> str:
        who = {WHO_CONTACT: "TA", WHO_USER: "我", WHO_BOTH: "两人"}.get(self.who, self.who)
        head = f"{self.name}（{who}）"
        if self.polarity == AVOID:
            head = f"不想去 {head}" if self.who == WHO_USER else f"TA 不想去 {head}"
        if self.confidence == INFERRED:
            head += "（猜的）"
        return head

    def to_detail(self) -> dict[str, object]:
        return {
            "name": self.name,
            "polarity": self.polarity,
            "who": self.who,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "note": self.note,
        }


@dataclass(frozen=True)
class TravelNote:
    """一条偏好或一条约束。两者形状一样，分开摆是因为问的问题不同：

    偏好管"想怎么玩"（省钱 / 爱拍照 / 怕累），约束管"什么时候、多少钱、几天"。
    """

    text: str
    who: str = WHO_CONTACT
    confidence: str = INFERRED
    evidence: tuple[str, ...] = ()

    def line(self) -> str:
        who = {WHO_CONTACT: "TA", WHO_USER: "我", WHO_BOTH: "两人"}.get(self.who, self.who)
        tail = "（猜的）" if self.confidence == INFERRED else ""
        return f"{self.text}（{who}）{tail}"

    def to_detail(self) -> dict[str, object]:
        return {
            "text": self.text,
            "who": self.who,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class TravelBrief:
    """一次"TA 可能想去哪"的结果。"""

    evidence: TravelEvidenceSet
    destinations: tuple[TravelDestination, ...] = ()
    preferences: tuple[TravelNote, ...] = ()
    constraints: tuple[TravelNote, ...] = ()
    unknown: tuple[str, ...] = ()     # 没依据、这次说不出来的
    failed: bool = False              # 模型没读成（挂了 / 返回不合法）
    model: str = ""
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """有没有给出东西 —— 一样都没有且没在报错，就是模型空手回来了。"""
        return bool(self.destinations or self.preferences or self.constraints)

    @property
    def declined(self) -> bool:
        """读了材料、明说"这里头没有依据" —— **有意的结果，不是失败**。

        跟回复链那边 `refusal` 一个意思：退出码要分开。材料里真没聊过旅游，
        或者压根一句相关的都没捞到，都算这一类。
        """
        return not self.ok and not self.failed

    def to_detail(self) -> dict[str, object]:
        """留给 `job_run` 的那份（任务流水 + 以后页面上那一轮）。

        **字段清单写在这里**：命令行写进库的和页面上看到的必须是同一份。
        证据一并留着 —— 旅游这张卡值不值得信，全看能不能核对回原话。
        """
        detail = self.evidence.to_detail()
        detail.update(
            {
                "destinations": [item.to_detail() for item in self.destinations],
                "preferences": [item.to_detail() for item in self.preferences],
                "constraints": [item.to_detail() for item in self.constraints],
                "unknown": list(self.unknown),
                "failed": self.failed,
                "model": self.model,
                "elapsed_ms": self.elapsed_ms,
                "warnings": list(self.warnings),
            }
        )
        return detail


__all__ = [
    "AVOID",
    "INFERRED",
    "KNOWN",
    "SOURCE_FACT",
    "SOURCE_MESSAGE",
    "SOURCE_REQUEST",
    "UNKNOWN",
    "WANT",
    "WHO_BOTH",
    "WHO_CONTACT",
    "WHO_USER",
    "TravelBrief",
    "TravelDestination",
    "TravelEvidence",
    "TravelEvidenceSet",
    "TravelNote",
]
