# src/domain/entities/user_profile.py
"""用户画像 —— 我自己是什么样的人。

两层：
- **稳定基线**（StyleStats）：句长、emoji 习惯、口头禅、敷衍倾向 —— 全部代码统计，
  比 LLM 描述准得多。
- **关系化差异**（RelationTone）：我对上级 / 平辈 / 家人 / 陌生人的口径不一样，
  这正是"对不同人有不同态度"的全局侧写。

LLM 只写文字结论（traits / boundaries / relation_tones 的描述），数字一律代码算。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


#####应该是每一个联系人都对应一个不同的用户画像，看似是一个用户对应一堆联系人，其实用户也对每个联系人也不一样，面对一千个联系人就会有一千个画像。
#####对待不同的contact有不同的user-profile，全局画像只做为底色
@dataclass(frozen=True)
class StyleStats:
    """我的语言风格基线（代码统计）。"""

    messages: int = 0                 # 统计了多少条"我发的"消息
    contacts_covered: int = 0         # 覆盖多少个会话
    avg_length: float = 0.0
    short_reply_ratio: float = 0.0    # <=3 字的比例
    emoji_rate: float = 0.0           # 含 emoji 或表情消息的比例
    question_rate: float = 0.0        # 反问/发问的比例
    particles: tuple[tuple[str, int], ...] = ()   # 语气词频次 top（啊/吧/呢/啦…）
    phrases: tuple[tuple[str, int], ...] = ()     # 高频短语 top（口头禅候选）


@dataclass(frozen=True)
class UserTrait:
    """关于我自己的结论，带支撑度。"""

    statement: str
    support: int = 1
    confidence: str = "low"

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(self.confidence, self.confidence)


@dataclass(frozen=True)
class RelationTone:
    """对某一类关系的口径差异。"""

    relation_type: str               # 上级/客户、平辈朋友、家人、陌生人…
    description: str                 # LLM 写的口径描述
    avg_length: float | None = None  # 代码算：该关系下我的平均句长（有数据才有）
    sample_contacts: tuple[str, ...] = ()   # 代码填：这类关系里的联系人举例


@dataclass(frozen=True)
class UserProfile:
    """全局画像（一次渲染 = 一个版本快照）。"""

    version: int = 1
    updated_at: datetime | None = None
    contacts_analyzed: int = 0
    facts_used: int = 0
    style: StyleStats = StyleStats()
    traits: tuple[UserTrait, ...] = ()
    boundaries: tuple[str, ...] = ()
    tones: tuple[RelationTone, ...] = ()

    @property
    def confidence(self) -> str:
        if self.style.messages >= 500 and self.contacts_analyzed >= 5:
            return "high"
        if self.style.messages >= 100 and self.contacts_analyzed >= 2:
            return "medium"
        return "low"

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(self.confidence, self.confidence)
