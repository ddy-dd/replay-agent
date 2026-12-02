# src/infrastructure/adapters/llm/profile_analyst.py
"""用大模型读对话 —— ProfileAnalyst 端口的实现。

这一层干三件事：拼 prompt、调模型、**把模型返回的 json 翻译成领域对象**。
翻译过程一律往保守方向兜底：

- **没照格式回 → 报错，不是"没有事实"**。返回里没有 facts 数组、或者回了一串却
  一条都认不出来，都要抛 LlmError：用例那边"空列表"意味着"这段分析过了、
  不用再看"，把格式错误混进去，等于让一次乱回把一段历史永久作废（见
  `use_cases/profile_refresh.py` 的"失败不记进度"）；
- 认不出的 subject / 场景 → 丢掉或算 OTHER，绝不猜；
- basic_facts 引用了不存在的事实编号 → 置信度压到最低（宁可信它没依据）；
- 模型没写的场景 → 留空（场景表以代码算出的权重为准）；
- 模型多写的场景 → 丢弃（没有证据的场景不该出现在关系卡里）。

抽事实和渲染画像可以配不同模型（config 里的 extract_model / compose_model）：
抽事实要便宜、稳；渲染要会写中文。两者实现一致，所以共用一个类。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from src.application.dtos.analyst_draft import (
    ContactDraft,
    ExtractDraft,
    SceneText,
    ToneDraft,
    UserDraft,
)
from src.application.ports.llm_client import LlmClient, LlmError
from src.domain.entities.chat_message import ChatMessage, SenderRole
from src.domain.entities.contact_profile import Attitude, BasicFact, ContactProfile
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.fact import (
    Fact,
    FactCategory,
    FactSubject,
    make_fact_id,
    make_fact_key,
)
from src.domain.entities.user_profile import StyleStats, UserTrait
from src.domain.repositories.profile_repo import ExtractResponse
from src.domain.entities.scenes import Scene, parse_scene
from src.domain.services.profile_statistics import (
    FactGroup,
    SceneWeight,
    analyze_style,
    confidence_of,
    opaque_ratio,
    summarize_lengths,
)
from src.infrastructure.adapters.llm.prompt_templates import (
    COMPOSE_SYSTEM,
    EXTRACT_SYSTEM,
    USER_COMPOSE_SYSTEM,
    build_compose_user,
    build_extract_user,
    build_user_compose_user,
)

MAX_FACT_GROUPS = 80     # 渲染关系卡时最多给模型看几条事实（防止 prompt 过长）


class LlmProfileAnalyst:
    """两次模型调用之间的全部细节都封在这里。"""

    def __init__(self, extractor: LlmClient, composer: LlmClient | None = None) -> None:
        self._extractor = extractor
        self._composer = composer or extractor

    @property
    def model(self) -> str:
        return self._extractor.model

    # ---- 抽事实 ----

    def extract_facts(
        self,
        episode: ConversationEpisode,
        *,
        display_name: str,
        now: datetime,
        unknown_scenes: list[str] | None = None,
        previous: Sequence[ExtractResponse] = (),
    ) -> ExtractDraft:
        data = self._extractor.complete_json(
            system=EXTRACT_SYSTEM,
            user=build_extract_user(episode, display_name, previous=previous),
            temperature=0.1,
            purpose=f"extract:{display_name}",
        )
        scene = parse_scene(data.get("scene"), unknown=unknown_scenes)
        raw_facts = data.get("facts")
        if not isinstance(raw_facts, list):
            # **"没有事实"和"没照格式回"是两件事，不能都返回 []。**
            # 前者是正常结果（这段对话确实没什么可记的），用例那边会记上"分析过了"；
            # 后者是失败，必须抛出去让它下轮重试。混为一谈的后果是：一次乱回
            # （比如只写了 {"scene": "chat"}）就让整段历史被永久标记成"分析过了" ——
            # 它再也不会被看一眼，而且不留任何痕迹。
            raise LlmError(
                f"抽事实的返回里没有 facts 数组（拿到的是 {type(raw_facts).__name__}），"
                f"当成失败处理，别把这段记成已分析"
            )

        facts: list[Fact] = []
        for item in raw_facts:
            if not isinstance(item, dict):
                continue
            statement = str(item.get("statement") or "").strip()
            subject = _parse_subject(item.get("subject"))
            if not statement or subject is None:
                continue
            fact_key = make_fact_key(subject, scene, statement)
            facts.append(
                Fact(
                    fact_id=make_fact_id(episode.session_id, fact_key, episode.episode_id),
                    session_id=episode.session_id,
                    episode_id=episode.episode_id,
                    subject=subject,
                    category=FactCategory.parse(item.get("category")),
                    scene=scene,
                    statement=statement,
                    llm_confidence=_clamp(item.get("confidence"), 0.5),
                    evidence_ids=episode.message_ids,
                    quote_ids=_parse_quote_ids(item.get("quotes"), episode),
                    observed_at=episode.end,
                    extracted_at=now,
                    fact_key=fact_key,
                    model=self._extractor.model,
                )
            )
        if raw_facts and not facts:
            # 回了一串，但一条都没认出来（缺 statement、subject 不是约定值、元素不是对象）。
            # 这同样是"没照格式回"，不是"这段对话没有事实" —— 理由同上。
            raise LlmError(
                f"facts 里 {len(raw_facts)} 条一条都没认出来（缺 statement / subject 不认得），"
                f"当成失败处理"
            )
        # **原样吐的那段也带回去**（用例会存到这一段自己的记录上，下一段抽事实时当
        # 上下文）。它是重新序列化回来的 —— 模型那边拿到的就是这个 dict，内容一致。
        return ExtractDraft(
            facts=tuple(facts), response=json.dumps(data, ensure_ascii=False)
        )

    # ---- 渲染关系卡 ----

    def compose_contact(
        self,
        *,
        display_name: str,
        is_group: bool,
        weights: Sequence[SceneWeight],
        groups: Sequence[FactGroup],
        messages: Sequence[ChatMessage],
        episode_count: int = 0,
        evidence_messages: int = 0,
        previous: ContactProfile | None = None,
        unknown_scenes: list[str] | None = None,
    ) -> ContactDraft | None:
        if not groups:
            # 一条事实都没有：没有材料就写不出卡。**返回 None、不是空草稿** ——
            # 用例那边只有 `draft is None` 才会原样保住上一版；返回空草稿会被它
            # 当成"渲染成功"，把上一版的结论和态度整段抹掉（2026-10-27 复现过）。
            return None

        chosen = groups[:MAX_FACT_GROUPS]   # 组已按支撑度降序，截断只会砍掉边角
        my_avg, their_avg = summarize_lengths(messages)
        style = analyze_style(messages)
        mine = sum(1 for m in messages if m.sender_role is SenderRole.USER)

        user = build_compose_user(
            display_name=display_name,
            is_group=is_group,
            weights=weights,
            groups=chosen,
            messages=len(messages),
            evidence_messages=evidence_messages,
            episodes=episode_count or len(weights),
            my_messages=mine,
            their_messages=len(messages) - mine,
            my_avg=my_avg,
            their_avg=their_avg,
            my_emoji_rate=style.emoji_rate,
            my_short_rate=style.short_reply_ratio,
            their_blind_rate=opaque_ratio(
                [m for m in messages if m.sender_role is not SenderRole.USER]
            ),
            first_at=f"{messages[0].timestamp:%Y-%m-%d}" if messages else "未知",
            last_at=f"{messages[-1].timestamp:%Y-%m-%d}" if messages else "未知",
            previous=previous,
        )
        data = self._composer.complete_json(
            system=COMPOSE_SYSTEM,
            user=user,
            temperature=0.3,
            purpose=f"compose:{display_name}",
        )
        return _require_content(
            ContactDraft(
                basic_facts=_keep_previous_support(
                    _parse_basic_facts(data.get("basic_facts"), chosen), previous
                ),
                scene_texts=_parse_scene_texts(data.get("scenes"), unknown=unknown_scenes),
                attitude=_parse_attitude(data.get("attitude")),
            ),
            what="关系卡",
        )

    # ---- 渲染用户画像 ----

    def compose_user(
        self,
        *,
        style: StyleStats,
        groups: Sequence[FactGroup],
        contacts: int = 0,
    ) -> UserDraft:
        if not groups:
            return UserDraft()

        chosen = groups[:MAX_FACT_GROUPS]
        fact_lines = [
            f"f{index} [{group.subject}/{group.category}] {group.statement}  ×{group.support}"
            for index, group in enumerate(chosen, start=1)
        ]
        user = build_user_compose_user(
            contacts=contacts,
            facts=len(chosen),
            messages=style.messages,
            avg_len=style.avg_length,
            short_rate=style.short_reply_ratio,
            emoji_rate=style.emoji_rate,
            particles=style.particles,
            phrases=style.phrases,
            fact_lines=fact_lines,
        )
        data = self._composer.complete_json(
            system=USER_COMPOSE_SYSTEM,
            user=user,
            temperature=0.3,
            purpose="compose:user",
        )
        return _require_content(
            UserDraft(
                traits=tuple(
                    UserTrait(statement=statement, support=support, confidence=confidence_of(support, score))
                    for statement, support, score in _parse_traits(data.get("traits"), chosen)
                ),
                boundaries=_str_tuple(data.get("boundaries")),
                tones=tuple(
                    ToneDraft(
                        relation_type=str(item.get("relation_type") or "").strip(),
                        description=str(item.get("description") or "").strip(),
                        contacts=_str_tuple(item.get("contacts")),
                    )
                    for item in (data.get("tones") or ())
                    if isinstance(item, dict) and str(item.get("relation_type") or "").strip()
                ),
            ),
            what="我的画像",
        )


# ---------------------------------------------------------------- 解析兜底

def _require_content(draft: ContactDraft | UserDraft, *, what: str):
    """草稿里**一个可用字段都没有** → 抛错，不能当成"渲染成功"。

    模型回 `{}` / `{"traits": []}` 这类"语法合法但空"的 json 时，每个字段都被
    解析成空，函数会返回一份非 None 的空草稿 —— 用例那边只有 `draft is None`
    才保留上一版，于是上一版的结论和态度被整段抹掉。

    （2026-10-27 修过一次同类问题，那次修的是"一条事实都没有"；这次补的是
    "有事实、但模型给了空答案"。两次都是同一个坑：**空 ≠ 成功**。）
    """
    if isinstance(draft, ContactDraft):
        empty = not draft.basic_facts and not draft.scene_texts and draft.attitude is None
    else:
        empty = not draft.traits and not draft.boundaries and not draft.tones
    if empty:
        raise LlmError(f"渲染{what}：模型回了一个空 json（没有任何可用字段）")
    return draft


def _clamp(value: object, default: float) -> float:
    try:
        number = float(value)     # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _str_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        return tuple(text for text in (str(x).strip() for x in value) if text)
    return ()


def _parse_quote_ids(value: object, episode: ConversationEpisode) -> tuple[str, ...]:
    """模型指名的行号（`m3`）→ 真正的 `message_id`（**指名的一条不砍**）。

    **认不出来的直接丢掉，不猜**：不是数组、不是 `m数字`、行号越界、重复的，全都不要 ——
    存进去的每一条都要能在库里取回一条真的消息，否则检索那边就白挂了。
    """
    if not isinstance(value, (list, tuple)):
        return ()
    picked: list[str] = []
    for raw in value:
        text = str(raw or "").strip().lstrip("mM")
        if not text.isdigit():
            continue
        index = int(text) - 1          # 渲染时从 m1 开始
        if not 0 <= index < len(episode.messages):
            continue
        message_id = episode.messages[index].message_id
        if message_id not in picked:
            picked.append(message_id)
    return tuple(picked)


def _parse_subject(value: object) -> FactSubject | None:
    text = str(value or "").strip().lower()
    return FactSubject(text) if text in FactSubject._value2member_map_ else None


def _group_by_ref(reference: str, groups: Sequence[FactGroup]) -> FactGroup | None:
    """把模型写的 "f3" 换成事实组；编号越界或不是编号就不认。"""
    text = reference.strip().lower().lstrip("f")
    if not text.isdigit():
        return None
    index = int(text) - 1
    return groups[index] if 0 <= index < len(groups) else None


def _support_from_refs(
    raw_refs: object, groups: Sequence[FactGroup]
) -> tuple[int, float]:
    """结论的支撑度 = 它引用的事实里最结实的那个（取最大，不累加，避免虚高）。"""
    support, score = 0, 0.0
    for reference in _str_tuple(raw_refs):
        group = _group_by_ref(reference, groups)
        if group is None:
            continue
        support = max(support, group.support)
        score = max(score, group.llm_confidence)
    return support, score


def _parse_basic_facts(raw: object, groups: Sequence[FactGroup]) -> tuple[BasicFact, ...]:
    if not isinstance(raw, list):
        return ()
    results: list[BasicFact] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        statement = str(item.get("statement") or "").strip()
        if not statement:
            continue
        support, score = _support_from_refs(item.get("fact_ids"), groups)
        if support == 0:
            # 没引用到任何事实：留着（可能是句有价值的概括），但置信度压到最低
            support, score = 1, 0.3
        results.append(
            BasicFact(
                statement=statement,
                support=support,
                confidence=confidence_of(support, score),
            )
        )
    return tuple(results)


def _keep_previous_support(
    facts: tuple[BasicFact, ...], previous: ContactProfile | None
) -> tuple[BasicFact, ...]:
    """原话保留的结论，沿用上一版的支撑度。

    上一版卡是**只回放文字、不回放数字**的（见 prompt_templates 的 `_render_previous_card`），
    这是有意的：数字本来就该由代码维护。但副作用是模型没法重新引用事实编号 ——
    上一版卡里的 f 编号说的是**那一轮**的清单，这一轮早换了。
    于是"没被推翻、原话保留"的结论每轮都被当成"没引用到任何事实"，
    支撑度掉到 1、置信度掉到最低 —— 卡越刷越像没依据，而它其实一直有。
    按**同一句话**认回来就够了：改了措辞就说明是模型重新下的结论，那就按新事实重算。
    """
    if previous is None or not previous.basic_facts:
        return facts
    kept = {fact.statement: fact for fact in previous.basic_facts}
    result: list[BasicFact] = []
    for fact in facts:
        old = kept.get(fact.statement)
        # 只有"这轮没引用到任何事实"（support 掉到了兜底的 1）才认领，
        # 模型真引用了新事实就按新的算。
        if old is not None and fact.support <= 1 and old.support > 1:
            result.append(BasicFact(statement=fact.statement, support=old.support,
                                    confidence=old.confidence))
        else:
            result.append(fact)
    return tuple(result)


def _parse_traits(raw: object, groups: Sequence[FactGroup]) -> list[tuple[str, int, float]]:
    if not isinstance(raw, list):
        return []
    results: list[tuple[str, int, float]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        statement = str(item.get("statement") or "").strip()
        if not statement:
            continue
        support, score = _support_from_refs(item.get("fact_ids"), groups)
        if support == 0:
            support, score = 1, 0.3
        results.append((statement, support, score))
    return results


def _parse_scene_texts(
    raw: object, *, unknown: list[str] | None = None
) -> tuple[SceneText, ...]:
    """模型给同一个场景写了多遍时只取第一遍；空壳丢掉。"""
    if not isinstance(raw, list):
        return ()
    texts: dict[Scene, SceneText] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        scene = parse_scene(item.get("scene"), unknown=unknown)
        text = SceneText(
            scene=scene,
            description=str(item.get("description") or "").strip(),
            my_response=str(item.get("my_response") or "").strip(),
            notes=_str_tuple(item.get("notes")),
        )
        if not (text.description or text.my_response or text.notes):
            continue
        texts.setdefault(scene, text)
    return tuple(texts.values())


def _parse_attitude(raw: object) -> Attitude | None:
    if not isinstance(raw, dict):
        return None
    attitude = Attitude(
        relationship=str(raw.get("relationship") or "").strip(),
        closeness=str(raw.get("closeness") or "").strip(),
        my_stance=str(raw.get("my_stance") or "").strip(),
        my_typical_reply=str(raw.get("my_typical_reply") or "").strip(),
        boundaries=_str_tuple(raw.get("boundaries")),
        open_loops=_str_tuple(raw.get("open_loops")),
    )
    if not any(
        (attitude.relationship, attitude.closeness, attitude.my_stance,
         attitude.my_typical_reply, attitude.boundaries, attitude.open_loops)
    ):
        return None
    return attitude
