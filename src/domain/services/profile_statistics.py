# src/domain/services/profile_statistics.py
"""画像里"数字"的那一半 —— 全部由代码算，不经过 LLM。

三条规则：
1. 权重 = 近因加权的消息占比（半衰期 30 天），不是简单计数 —— 上个月天天聊、
   这个月不聊了，权重必须掉下来。
2. 趋势 = 近 7 天占比 vs 全期占比，涨跌都看得见（"情绪低落场景一周内从 0.02
   涨到 0.13"本身就是重要信号）。
3. 置信度 = 证据量决定的。证据不够就标低，宁可画像薄一点，也不要编。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from src.domain.entities.chat_message import ChatMessage, MessageContentType, SenderRole
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.fact import Fact
from src.domain.entities.scenes import Scene
from src.domain.entities.user_profile import StyleStats

HALF_LIFE_DAYS = 30.0    # 记忆半衰期：30 天前的互动，权重减半
RECENT_DAYS = 7          # "最近"的窗口
# 没转写的语音最多记几个时间点。存的是"去哪儿找"，不是全部账 ——
# 20 条足够把位置指出来（页面只摆前几条），而几百条时间点塞进画像 payload 没必要。
VOICE_POSITION_LIMIT = 20


# ---- 场景权重 ----

@dataclass(frozen=True)
class SceneWeight:
    scene: Scene
    weight: float
    trend: str               # rising / stable / falling
    message_count: int
    recent_count: int        # 近 7 天消息数
    fact_count: int
    confidence: str
    last_seen: datetime | None = None


def _decay(now: datetime, when: datetime, half_life_days: float = HALF_LIFE_DAYS) -> float:
    age_days = max(0.0, (now - when).total_seconds() / 86400.0)
    return 0.5 ** (age_days / half_life_days)


def _confidence_of(message_count: int, fact_count: int) -> str:
    if message_count >= 8 and fact_count >= 3:
        return "high"
    if message_count >= 4 and fact_count >= 1:
        return "medium"
    return "low"


def compute_scene_weights(
    episodes: Sequence[ConversationEpisode],
    facts: Sequence[Fact],
    *,
    now: datetime | None = None,
    half_life_days: float = HALF_LIFE_DAYS,
    recent_days: int = RECENT_DAYS,
) -> tuple[SceneWeight, ...]:
    """按场景聚合近因加权后的权重、趋势、置信度。"""
    now = now or datetime.now()
    recent_cutoff = now - timedelta(days=recent_days)

    # 片段 -> 场景：一个片段里抽出的事实可能被标了不同场景，取多数
    scene_votes: dict[str, Counter[Scene]] = {}
    facts_per_scene: Counter[Scene] = Counter()
    for fact in facts:
        facts_per_scene[fact.scene] += 1
        scene_votes.setdefault(fact.episode_id, Counter())[fact.scene] += 1
    scene_of_episode = {
        episode_id: votes.most_common(1)[0][0] for episode_id, votes in scene_votes.items()
    }

    decayed: Counter[Scene] = Counter()
    raw: Counter[Scene] = Counter()
    recent: Counter[Scene] = Counter()
    last_seen: dict[Scene, datetime] = {}

    for episode in episodes:
        scene = scene_of_episode.get(episode.episode_id)
        if scene is None:
            continue
        size = len(episode.messages)
        decayed[scene] += size * _decay(now, episode.end, half_life_days)
        raw[scene] += size
        if episode.end >= recent_cutoff:
            recent[scene] += size
        last_seen[scene] = max(last_seen.get(scene, episode.end), episode.end)

    total_decayed = sum(decayed.values())
    total_recent = sum(recent.values())

    results: list[SceneWeight] = []
    for scene, decayed_count in decayed.most_common():
        weight = decayed_count / total_decayed if total_decayed else 0.0
        recent_count = recent.get(scene, 0)
        recent_share = recent_count / total_recent if total_recent else 0.0

        if recent_count >= 3 and recent_share > weight * 1.5:
            trend = "rising"
        elif weight > 0 and recent_share < weight * 0.6 and raw[scene] >= 8:
            trend = "falling"
        else:
            trend = "stable"

        results.append(
            SceneWeight(
                scene=scene,
                weight=weight,
                trend=trend,
                message_count=raw[scene],
                recent_count=recent_count,
                fact_count=facts_per_scene.get(scene, 0),
                confidence=_confidence_of(raw[scene], facts_per_scene.get(scene, 0)),
                last_seen=last_seen.get(scene),
            )
        )
    return tuple(results)


# ---- 语言风格 ----

_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f1e6-\U0001f1ff⬀-⯿️]"
)
_PUNCT_RE = re.compile(r"[\s，。、！？；：,.!?;:~〜～\"'“”‘’()（）\[\]【】]+")
_QUESTION_RE = re.compile(r"[?？]$|吗$|呢$|咋|怎么|为什么|多少|几点|哪儿|什么")
# 中文里最常见的语气词，用来抓"说话的口吻"
_PARTICLES = ("啊", "吧", "呢", "啦", "嘛", "哈", "呀", "哦", "嗯", "额", "呃", "诶", "哎", "嘿", "唉", "喔", "噢")


def _normalize_text(text: str) -> str:
    return _PUNCT_RE.sub("", text or "")


def analyze_style(messages: Sequence[ChatMessage], *, contacts_covered: int = 0) -> StyleStats:
    """统计"我发的消息"的风格特征（句长、emoji、口头禅、敷衍度）。"""
    mine = [m for m in messages if m.sender_role is SenderRole.USER]
    if not mine:
        return StyleStats(contacts_covered=contacts_covered)

    lengths = [len(m.content) for m in mine]
    short = sum(1 for length in lengths if length <= 3)
    emoji = sum(
        1 for m in mine
        if m.content_type is MessageContentType.EMOJI or _EMOJI_RE.search(m.content)
    )
    question = sum(1 for m in mine if _QUESTION_RE.search(m.content.strip()))

    particles: Counter[str] = Counter()
    phrases: Counter[str] = Counter()
    for message in mine:
        content = message.content
        for particle in _PARTICLES:
            count = content.count(particle)
            if count:               # 注意：+= 0 会把没用过的语气词也塞进 Counter
                particles[particle] += count
        normalized = _normalize_text(content)
        # 整句重复出现才算口头禅（"呵呵哒""嗯嗯""好嘞"这种）
        if 1 <= len(normalized) <= 12 and not content.startswith("["):
            phrases[normalized] += 1

    return StyleStats(
        messages=len(mine),
        contacts_covered=contacts_covered,
        avg_length=round(sum(lengths) / len(lengths), 1),
        short_reply_ratio=round(short / len(mine), 2),
        emoji_rate=round(emoji / len(mine), 2),
        question_rate=round(question / len(mine), 2),
        particles=tuple(particles.most_common(8)),
        phrases=tuple((p, n) for p, n in phrases.most_common(12) if n >= 3),
    )


# ---- 事实归组与置信度 ----

@dataclass(frozen=True)
class FactGroup:
    """同一个结论的多条事实归成一组，支撑度就是它们的条数。"""

    fact_key: str
    subject: str
    category: str
    scene: Scene
    statement: str          # 取最近一次的说法
    support: int            # 被多少个片段支撑
    llm_confidence: float   # 组内最高
    evidence_count: int     # 去重后的证据消息数
    first_seen: datetime
    last_seen: datetime

    @property
    def confidence(self) -> str:
        return confidence_of(self.support, self.llm_confidence)

    @property
    def confidence_label(self) -> str:
        return {"high": "高", "medium": "中", "low": "低"}[self.confidence]


def confidence_of(support: int, llm_confidence: float) -> str:
    """置信度 = LLM 自评 × 支撑度。两个都够才算"高"。"""
    score = 0.6 * max(0.0, min(1.0, llm_confidence)) + 0.4 * min(1.0, support / 3.0)
    if score >= 0.72:
        return "high"
    if score >= 0.5:
        return "medium"
    return "low"


def group_facts(facts: Sequence[Fact]) -> tuple[FactGroup, ...]:
    """按 fact_key 归组，按支撑度降序（支撑多的排在前面，渲染时更靠前）。"""
    buckets: dict[str, list[Fact]] = {}
    for fact in facts:
        buckets.setdefault(fact.fact_key, []).append(fact)

    groups: list[FactGroup] = []
    for fact_key, items in buckets.items():
        items.sort(key=lambda f: f.observed_at)
        evidence: set[str] = set()
        for item in items:
            evidence.update(item.evidence_ids)
        groups.append(
            FactGroup(
                fact_key=fact_key,
                subject=items[-1].subject.value,
                category=items[-1].category.value,
                scene=items[-1].scene,
                statement=items[-1].statement,
                support=len(items),
                llm_confidence=max(f.llm_confidence for f in items),
                evidence_count=len(evidence),
                first_seen=items[0].observed_at,
                last_seen=items[-1].observed_at,
            )
        )
    groups.sort(key=lambda g: (-g.support, -g.last_seen.timestamp()))
    return tuple(groups)


def summarize_lengths(messages: Sequence[ChatMessage]) -> tuple[float, float]:
    """返回（我发的平均句长, 对方发的平均句长）。"""
    mine = [len(m.content) for m in messages if m.sender_role is SenderRole.USER]
    theirs = [len(m.content) for m in messages if m.sender_role is not SenderRole.USER]
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else 0.0
    return avg(mine), avg(theirs)


# ---- 覆盖率 ----
# 微信里很大一部分消息我们**看不到内容**：语音、图片、文件、表情、链接。
# 这些消息只留下一个 [语音] 这样的占位符。真实数据里这个比例常常超过一半，
# 如果不说明，画像会得出"TA 话少 / TA 很冷淡"这种**由不可见造成**的结论 ——
# 这是最容易悄悄翻车的地方，所以它必须是一个显式数字。

_VISIBLE_TYPES = (
    MessageContentType.TEXT,
    MessageContentType.QUOTE,
    MessageContentType.VOICE,   # 语音带微信转写的文字，是能读的
)


def opaque_ratio(messages: Sequence[ChatMessage]) -> float:
    """看不到内容的消息占比（文字、引用回复、带转写的语音是能读的）。"""
    if not messages:
        return 0.0
    opaque = sum(1 for m in messages if m.content_type not in _VISIBLE_TYPES)
    return round(opaque / len(messages), 2)


def untranscribed_voices(messages: Sequence[ChatMessage]) -> tuple[ChatMessage, ...]:
    """还没拿到转写的语音 —— **一条条给出来**，不只是个数。

    微信的语音转写不是后台自动跑的：你得点开那个聊天，微信才会把转写结果写进本地库。
    所以这件事就是在告诉用户："点开这个聊天，下次同步画像就能补上一块"。

    为什么要给消息本身而不是一个数：**光说"有 12 条没转写"没法动手** ——
    页面上要能指出它们在哪（时间点），不然还得自己去聊天里一条条翻。
    条数就是 `len(...)`，不另写一个函数数一遍。
    """
    return tuple(
        m for m in messages
        if m.content_type is MessageContentType.MIXED and m.content.startswith("[语音]")
    )
