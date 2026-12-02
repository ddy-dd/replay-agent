# src/domain/entities/contact_profile.py
"""联系人画像 —— 关系卡。

一层基础事实（不随场景变）+ 一组场景片段（同一个人在不同场景下不一样，带权重）
+ 我对TA的态度。

**所有数字（权重、趋势、证据条数、置信度）都由代码算**，LLM 只负责写文字描述。
原因：LLM 算不准数字，而数字恰恰是"这个人到底什么样、我该怎么对他"的关键，
必须可解释、可复现、能看出趋势。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from src.domain.entities.scenes import Scene


@dataclass(frozen=True)
class BasicFact:
    """不随场景变的结论（身份、脾性、忌讳）。"""

    statement: str
    support: int = 1        # 被多少个对话片段支撑（代码算）
    confidence: str = "low"  # high / medium / low（代码算）

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(self.confidence, self.confidence)


@dataclass(frozen=True)
class SceneFacet:
    """某个场景下 TA 的表现，以及我该怎么回。"""

    scene: Scene
    description: str          # LLM：TA 在这个场景下的表现
    my_response: str          # LLM：我在这个场景下该怎么回
    notes: tuple[str, ...] = ()
    # ---- 以下全部由代码算 ----
    weight: float = 0.0       # 近因加权占比
    trend: str = "stable"     # rising / stable / falling
    message_count: int = 0
    recent_count: int = 0     # 近 7 天消息数
    fact_count: int = 0
    confidence: str = "low"

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(self.confidence, self.confidence)

    @property
    def trend_arrow(self) -> str:
        return {"rising": "↑上升", "falling": "↓下降", "stable": "→平稳"}.get(self.trend, self.trend)


@dataclass(frozen=True)
class Attitude:
    """我对这个联系人的态度 —— 生成回复时决定"用什么口气"。"""

    relationship: str = ""             # 关系性质：室友 / 妈 / 同事 / 客户
    closeness: str = ""                # 亲疏
    my_stance: str = ""                # 我对TA的态度（愿意搭理吗、耐心如何）
    my_typical_reply: str = ""         # 我的典型回法（长度、语气、口头禅）
    boundaries: tuple[str, ...] = ()   # 我的边界/忌讳
    open_loops: tuple[str, ...] = ()   # 未决事项（答应过的、还欠着的）


@dataclass(frozen=True)
class ProfileStats:
    """代码算出来的客观统计，用来校验画像有没有胡说。"""

    messages: int = 0
    my_messages: int = 0
    their_messages: int = 0
    my_avg_length: float = 0.0
    their_avg_length: float = 0.0
    my_emoji_rate: float = 0.0
    my_short_reply_ratio: float = 0.0  # 我回复 <=3 字的比例，敷衍度参考
    their_opaque_ratio: float = 0.0    # 对方消息里我们看不到内容的比例（语音/图片/文件…）
    ###可以在网页后端做一个当前有xxx条语未转写的提醒，并指出位置
    their_untranscribed_voice: int = 0 # 对方还没转写的语音条数（点开聊天就能补上）
    # 上面那些语音**在哪儿**：时间点，最多留 `profile_statistics.VOICE_POSITION_LIMIT`
    # 条（够把位置指出来就行，不必把几百条都存下来）。
    # 跟条数是**同一次统计的两个面**（`profile_refresh` 里挨着写的），不是两次算法。
    # 老版本画像里没有这一项，所以可能是空的 —— 那时条数照报，只是点不出位置。
    their_untranscribed_voice_at: tuple[datetime, ...] = ()


@dataclass(frozen=True)
class ContactProfile:
    """一个联系人的完整画像（一次渲染的结果，等于一个版本快照）。"""

    session_id: str
    display_name: str
    is_group: bool = False
    version: int = 1
    updated_at: datetime | None = None

    # 证据规模：画像有多可信，先看这个。
    # **这里全是"已分析的"口径** —— 事实只可能从分析过的片段里来。这个聊天一共
    # 多少条、跨多久是另一回事（见 stats / first_message_at），两个数混起来，
    # 一张只读了 3 个片段的卡会看起来像读过整个聊天。
    evidence_messages: int = 0
    evidence_episodes: int = 0
    evidence_facts: int = 0
    evidence_from: datetime | None = None   # 已分析片段覆盖到的起点
    evidence_to: datetime | None = None     # 已分析片段覆盖到的终点

    # 整个聊天的跨度（不是证据）
    first_message_at: datetime | None = None
    last_message_at: datetime | None = None

    basic_facts: tuple[BasicFact, ...] = ()
    scenes: tuple[SceneFacet, ...] = ()
    attitude: Attitude | None = None
    stats: ProfileStats = field(default_factory=ProfileStats)

    @property
    def confidence(self) -> str:
        """整体可信度：证据太少就明说，别硬编人格。"""
        if self.evidence_messages >= 200 and self.evidence_facts >= 20:
            return "high"
        if self.evidence_messages >= 60 and self.evidence_facts >= 8:
            return "medium"
        return "low"

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}.get(self.confidence, self.confidence)

    def scene(self, scene: Scene) -> SceneFacet | None:
        for facet in self.scenes:
            if facet.scene == scene:
                return facet
        return None
