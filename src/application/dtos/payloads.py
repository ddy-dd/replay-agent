# src/application/dtos/payloads.py
"""实体 ↔ 纯数据的那一份映射。

**为什么要有这个文件。** 同一张画像有三个人要读它：

    仓储    写进 `contact_profile.payload` 那一列，还要能原样读回来
    接口    发给页面（要能直接进 `json.dumps`）
    命令行  渲染成给人看的卡片（读实体本身，不读这里）

仓储和接口原来各写了一份字段清单，两份**连 key 名都一模一样**。加一个字段就得改
两处，漏一处不报错：库里存着、页面上没有，或者反过来 —— 而且没人会发现。
清单从此只有这一份。

**这个形状是"存"的形状**（`payload` 那一列），字段名跟实体一一对应，不是另起一套
叫法。接口那边只在此之上加人话标签（见 `interfaces/web/api.py`），不重列一遍数字。

时间戳和 json 的写法在 `serialization.py`（那是全项目的，不是画像的 ——
消息、调用账、任务流水都在用）。
"""

from __future__ import annotations

from datetime import datetime

from src.domain.entities.contact_profile import (
    Attitude,
    BasicFact,
    ContactProfile,
    ProfileStats,
    SceneFacet,
)
from src.domain.entities.scenes import parse_scene
from src.domain.entities.user_profile import (
    RelationTone,
    StyleStats,
    UserProfile,
    UserTrait,
)

from src.application.dtos.serialization import dump_time, load_time


# ---------------------------------------------------------------- 联系人画像

def _facet_to_dict(facet: SceneFacet) -> dict:
    return {
        "scene": facet.scene.value,
        "description": facet.description,
        "my_response": facet.my_response,
        "notes": list(facet.notes),
        "weight": facet.weight,
        "trend": facet.trend,
        "message_count": facet.message_count,
        "recent_count": facet.recent_count,
        "fact_count": facet.fact_count,
        "confidence": facet.confidence,
    }


def _facet_from_dict(data: dict) -> SceneFacet:
    return SceneFacet(
        scene=parse_scene(data.get("scene")),
        description=str(data.get("description") or ""),
        my_response=str(data.get("my_response") or ""),
        notes=tuple(str(x) for x in (data.get("notes") or ())),
        weight=float(data.get("weight") or 0.0),
        trend=str(data.get("trend") or "stable"),
        message_count=int(data.get("message_count") or 0),
        recent_count=int(data.get("recent_count") or 0),
        fact_count=int(data.get("fact_count") or 0),
        confidence=str(data.get("confidence") or "low"),
    )


def profile_payload(profile: ContactProfile) -> dict:
    """一张关系卡存进 `payload` 列的形状。"""
    return {
        "basic_facts": [
            {"statement": f.statement, "support": f.support, "confidence": f.confidence}
            for f in profile.basic_facts
        ],
        "scenes": [_facet_to_dict(f) for f in profile.scenes],
        "attitude": None if profile.attitude is None else {
            "relationship": profile.attitude.relationship,
            "closeness": profile.attitude.closeness,
            "my_stance": profile.attitude.my_stance,
            "my_typical_reply": profile.attitude.my_typical_reply,
            "boundaries": list(profile.attitude.boundaries),
            "open_loops": list(profile.attitude.open_loops),
        },
        "stats": stats_dict(profile.stats),
        "evidence": {
            "messages": profile.evidence_messages,
            "episodes": profile.evidence_episodes,
            "facts": profile.evidence_facts,
            "from": dump_time(profile.evidence_from),
            "to": dump_time(profile.evidence_to),
            # 整个聊天的跨度，不是证据跨度 —— 两个数混起来，一张只读了 3 个片段的
            # 卡会看起来像读过整个聊天（见 ContactProfile 的说明）
            "first_message_at": dump_time(profile.first_message_at),
            "last_message_at": dump_time(profile.last_message_at),
        },
    }


def stats_dict(stats: ProfileStats) -> dict:
    return {
        "messages": stats.messages,
        "my_messages": stats.my_messages,
        "their_messages": stats.their_messages,
        "my_avg_length": stats.my_avg_length,
        "their_avg_length": stats.their_avg_length,
        "my_emoji_rate": stats.my_emoji_rate,
        "my_short_reply_ratio": stats.my_short_reply_ratio,
        "their_opaque_ratio": stats.their_opaque_ratio,
        "their_untranscribed_voice": stats.their_untranscribed_voice,
        # 那些语音在哪儿（时间点）。存成字符串，页面直接切片显示，不用再解析
        "their_untranscribed_voice_at": [
            dump_time(at) for at in stats.their_untranscribed_voice_at
        ],
    }


def profile_from_payload(
    payload: dict,
    *,
    session_id: str,
    display_name: str,
    is_group: bool,
    version: int,
    updated_at: datetime | None,
) -> ContactProfile:
    """从 `payload` 列读回一张关系卡。

    前五个参数是**表上的列**、不是 payload 里的 —— 它们要能单独查（按版本翻、
    按名字排），所以没有塞进 JSON 里。
    """
    evidence = payload.get("evidence") or {}
    stats = payload.get("stats") or {}
    attitude_raw = payload.get("attitude")
    return ContactProfile(
        session_id=session_id,
        display_name=display_name,
        is_group=is_group,
        version=version,
        updated_at=updated_at,
        evidence_messages=int(evidence.get("messages") or 0),
        evidence_episodes=int(evidence.get("episodes") or 0),
        evidence_facts=int(evidence.get("facts") or 0),
        evidence_from=load_time(evidence.get("from")),
        evidence_to=load_time(evidence.get("to")),
        first_message_at=load_time(evidence.get("first_message_at")),
        last_message_at=load_time(evidence.get("last_message_at")),
        basic_facts=tuple(
            BasicFact(
                statement=str(item.get("statement") or ""),
                support=int(item.get("support") or 1),
                confidence=str(item.get("confidence") or "low"),
            )
            for item in (payload.get("basic_facts") or ())
            if isinstance(item, dict)
        ),
        scenes=tuple(
            _facet_from_dict(item)
            for item in (payload.get("scenes") or ())
            if isinstance(item, dict)
        ),
        attitude=None if not isinstance(attitude_raw, dict) else Attitude(
            relationship=str(attitude_raw.get("relationship") or ""),
            closeness=str(attitude_raw.get("closeness") or ""),
            my_stance=str(attitude_raw.get("my_stance") or ""),
            my_typical_reply=str(attitude_raw.get("my_typical_reply") or ""),
            boundaries=tuple(str(x) for x in (attitude_raw.get("boundaries") or ())),
            open_loops=tuple(str(x) for x in (attitude_raw.get("open_loops") or ())),
        ),
        stats=ProfileStats(
            messages=int(stats.get("messages") or 0),
            my_messages=int(stats.get("my_messages") or 0),
            their_messages=int(stats.get("their_messages") or 0),
            my_avg_length=float(stats.get("my_avg_length") or 0.0),
            their_avg_length=float(stats.get("their_avg_length") or 0.0),
            my_emoji_rate=float(stats.get("my_emoji_rate") or 0.0),
            my_short_reply_ratio=float(stats.get("my_short_reply_ratio") or 0.0),
            their_opaque_ratio=float(stats.get("their_opaque_ratio") or 0.0),
            their_untranscribed_voice=int(stats.get("their_untranscribed_voice") or 0),
            # 老版本画像里没有这一项（读不到就是空）—— 条数照报，只是点不出位置
            their_untranscribed_voice_at=tuple(
                at for at in (load_time(x) for x in
                              (stats.get("their_untranscribed_voice_at") or ()))
                if at is not None
            ),
        ),
    )


# ---------------------------------------------------------------- 我的画像

def user_payload(profile: UserProfile) -> dict:
    """我的默认画像存进 `payload` 列的形状。"""
    style = profile.style
    return {
        "contacts_analyzed": profile.contacts_analyzed,
        "facts_used": profile.facts_used,
        "style": {
            "messages": style.messages,
            "contacts_covered": style.contacts_covered,
            "avg_length": style.avg_length,
            "short_reply_ratio": style.short_reply_ratio,
            "emoji_rate": style.emoji_rate,
            "question_rate": style.question_rate,
            # (词, 次数) 两列，多的在前 —— 排好的顺序也是这份数据的一部分
            "particles": [list(x) for x in style.particles],
            "phrases": [list(x) for x in style.phrases],
        },
        "traits": [
            {"statement": t.statement, "support": t.support, "confidence": t.confidence}
            for t in profile.traits
        ],
        "boundaries": list(profile.boundaries),
        "tones": [
            {
                "relation_type": t.relation_type,
                "description": t.description,
                # 可能是 None（这类关系下算不出句长）—— 别填 0，0 字句长是句假话
                "avg_length": t.avg_length,
                "sample_contacts": list(t.sample_contacts),
            }
            for t in profile.tones
        ],
    }


def user_from_payload(
    payload: dict, *, version: int, updated_at: datetime | None
) -> UserProfile:
    style = payload.get("style") or {}
    return UserProfile(
        version=version,
        updated_at=updated_at,
        contacts_analyzed=int(payload.get("contacts_analyzed") or 0),
        facts_used=int(payload.get("facts_used") or 0),
        style=StyleStats(
            messages=int(style.get("messages") or 0),
            contacts_covered=int(style.get("contacts_covered") or 0),
            avg_length=float(style.get("avg_length") or 0.0),
            short_reply_ratio=float(style.get("short_reply_ratio") or 0.0),
            emoji_rate=float(style.get("emoji_rate") or 0.0),
            question_rate=float(style.get("question_rate") or 0.0),
            particles=tuple((str(w), int(n)) for w, n in (style.get("particles") or ())),
            phrases=tuple((str(w), int(n)) for w, n in (style.get("phrases") or ())),
        ),
        traits=tuple(
            UserTrait(
                statement=str(item.get("statement") or ""),
                support=int(item.get("support") or 1),
                confidence=str(item.get("confidence") or "low"),
            )
            for item in (payload.get("traits") or ())
            if isinstance(item, dict)
        ),
        boundaries=tuple(str(x) for x in (payload.get("boundaries") or ())),
        tones=tuple(
            RelationTone(
                relation_type=str(item.get("relation_type") or ""),
                description=str(item.get("description") or ""),
                avg_length=None if item.get("avg_length") is None else float(item["avg_length"]),
                sample_contacts=tuple(str(x) for x in (item.get("sample_contacts") or ())),
            )
            for item in (payload.get("tones") or ())
            if isinstance(item, dict)
        ),
    )


__all__ = [
    "profile_from_payload",
    "profile_payload",
    "stats_dict",
    "user_from_payload",
    "user_payload",
]
