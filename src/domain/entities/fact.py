# src/domain/entities/fact.py
"""原子事实 —— 画像的唯一证据层。

设计要点（决定了整套东西稳不稳）：

1. **事实不可变、只追加**。LLM 从某段对话里读出的事实，写进去就不再改。
2. **按"对话片段"抽取，幂等**。同一个片段只分析一次；重跑不会叠加、不会漂移。
3. **同一个结论被越多片段支撑越可信**，所以允许重复（"TA 情绪化"在多段里各出一条），
   重复度就是置信度的量化依据 —— 这部分由代码统计，不靠 LLM 自报。
4. **画像 = 事实的一个渲染视图**。画像写歪了，重渲染即可，证据永远还在。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from src.domain.entities.scenes import Scene


class FactSubject(str, Enum):
    """这条事实说的是谁。"""

    CONTACT = "contact"    # TA 是谁、什么脾性
    USER = "user"          # 我在这段关系里怎么表现
    RELATION = "relation"  # 我们俩的关系 / 我的态度 / 边界


class FactCategory(str, Enum):
    IDENTITY = "identity"      # 身份、背景、客观情况
    TRAIT = "trait"            # 性格、脾性
    PREFERENCE = "preference"  # 喜好、反感
    HABIT = "habit"            # 行为习惯（回得快慢、爱连发几条）
    EMOTION = "emotion"        # 情绪倾向
    BOUNDARY = "boundary"      # 我的边界 / 忌讳 / 底线
    EVENT = "event"            # 具体发生过的事
    PROMISE = "promise"        # 未决事项 / 承诺
    OTHER = "other"

    @classmethod
    def parse(cls, value: object) -> "FactCategory":
        text = str(value or "").strip().lower()
        if text in cls._value2member_map_:
            return cls(text)
        return cls.OTHER


_PUNCT_RE = re.compile(r"[\s，。、！？；：,.!?;:~〜～\"'“”‘’()（）\[\]【】]+")


def normalize_statement(text: str) -> str:
    """去掉标点和空白，用于判断"是不是同一个结论"。"""
    return _PUNCT_RE.sub("", text or "").lower()


def make_fact_key(subject: FactSubject, scene: Scene, statement: str) -> str:
    """事实指纹：同一个结论在不同片段里反复出现时，指纹相同。"""
    raw = f"{subject.value}\x1f{scene.value}\x1f{normalize_statement(statement)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def make_fact_id(session_id: str, fact_key: str, episode_id: str) -> str:
    """事实 ID 锚定在（会话 + 结论 + 片段）上：同一片段重跑不会产生新事实。"""
    raw = f"{session_id}\x1f{fact_key}\x1f{episode_id}"
    return hashlib.sha1(raw.encode()).hexdigest()


@dataclass(frozen=True)
class Fact:
    """从一段对话里读出的一条结论。"""

    fact_id: str
    session_id: str
    episode_id: str          # 来自哪个对话片段（幂等锚点）
    subject: FactSubject
    category: FactCategory
    scene: Scene
    statement: str           # 一句话结论，例："TA 情绪低落时要的是共情，不是解决方案"
    llm_confidence: float    # LLM 自报的 0~1（只作参考，最终置信度由代码算）
    evidence_ids: tuple[str, ...]   # 支撑这条结论的 message_id（抽取时读过的那一批）
    observed_at: datetime    # 这段话发生的时间
    extracted_at: datetime   # 抽取时间
    fact_key: str            # 结论指纹，用于统计支撑度
    model: str = ""
    # 抽取时**指名**的那几条（"这条结论是哪几句撑起来的"）。
    # 空 = 没说：老事实、或那一步没指名 —— 检索时退回整批 `evidence_ids` 现挑
    # （见 `ProfileRepository.evidence_of`）。**别把它和 evidence_ids 混起来**：
    # 那个是"这段对话我都读过"，这个是"就是这几句"。
    quote_ids: tuple[str, ...] = ()
