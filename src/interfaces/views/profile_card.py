# src/interfaces/views/profile_card.py
"""把画像渲染成给人看的"关系卡"。

单独放在 views 里，是因为**同一个画像要出现在很多地方**：命令行、以后的微信
机器人、以及生成回复时塞给模型的上下文。渲染一次、到处复用，别在每个入口各写一遍。

排版原则：先证据规模、再结论。让人一眼能判断"这张卡值不值得信"。
"""

from __future__ import annotations

from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.scenes import scene_label
from src.domain.entities.user_profile import UserProfile

from src.interfaces.views.layout import (
    day as _day,
    head as _head,
    minute as _time,
)


def _bullets(items, indent: str = "  · ") -> list[str]:
    return [f"{indent}{item}" for item in items] if items else [f"{indent}（无）"]


def render_contact_profile(profile: ContactProfile, *, with_stats: bool = True) -> str:
    """一个联系人的关系卡。"""
    lines: list[str] = []
    lines += _head(
        profile.display_name + ("（群聊）" if profile.is_group else ""),
        f"版本 {profile.version} · {_time(profile.updated_at)}",
    )

    # ---- 证据规模放最前面：信不信这张卡，先看这里 ----
    # 「证据」是**已分析片段**的账（事实就踩在这些消息上），「这个聊天一共」
    # 是另一回事。两个数并排放在同一行，一张只读了三个片段的卡会看起来像读过
    # 整个聊天 —— 实测就是这么被误导的，所以这里分成两行、各自说清口径。
    lines.append(
        f" 证据  {profile.evidence_messages} 条消息 · {profile.evidence_episodes} 个片段 · "
        f"{profile.evidence_facts} 条事实    可信度 {profile.confidence_label}"
    )
    total = profile.stats.messages
    analyzed = (
        f"，已分析 {profile.evidence_messages / total:.0%}" if total > 0 else ""
    )
    lines.append(
        f" 覆盖  {_day(profile.evidence_from)} ~ {_day(profile.evidence_to)}"
        f"   （这个聊天一共 {total} 条 · "
        f"{_day(profile.first_message_at)} ~ {_day(profile.last_message_at)}{analyzed}）"
    )
    lines.append("")

    lines.append("【基础】TA 是什么样的人")
    lines += _bullets(
        f"{fact.statement}    (支撑 {fact.support} · {fact.confidence_label})"
        for fact in profile.basic_facts
    )
    lines.append("")

    lines.append("【场景】不同情况下 TA 的样子（权重 = 近因加权占比）")
    if not profile.scenes:
        lines.append("  （还没分析出场景）")
    for facet in profile.scenes:
        lines.append(
            f"  ● {scene_label(facet.scene)}   权重 {facet.weight:.2f} {facet.trend_arrow}"
            f"   消息 {facet.message_count} 条（近7天 {facet.recent_count}）· 事实 {facet.fact_count} 条"
        )
        if facet.description:
            lines.append(f"      TA：{facet.description}")
        if facet.my_response:
            lines.append(f"      我该：{facet.my_response}")
        for note in facet.notes:
            lines.append(f"      备注：{note}")
    lines.append("")

    attitude = profile.attitude
    lines.append("【态度】我对TA")
    if attitude is None:
        lines.append("  （还没渲染出来）")
    else:
        for label, value in (
            ("关系", attitude.relationship),
            ("亲疏", attitude.closeness),
            ("我的态度", attitude.my_stance),
            ("典型回法", attitude.my_typical_reply),
        ):
            if value:
                lines.append(f"  {label}：{value}")
        if attitude.boundaries:
            for index, item in enumerate(attitude.boundaries):
                lines.append(f"  {'我的边界' if index == 0 else '        '}：{item}")
        if attitude.open_loops:
            for index, item in enumerate(attitude.open_loops):
                lines.append(f"  {'未了的事' if index == 0 else '        '}：{item}")
    lines.append("")

    if with_stats:
        stats = profile.stats
        lines.append("【客观统计】整个聊天（代码算的；上面的结论只踩在已分析的那部分上）")
        lines.append(f"  我 {stats.my_messages} 条 / TA {stats.their_messages} 条，共 {stats.messages} 条")
        lines.append(
            f"  平均句长：我 {stats.my_avg_length} 字，TA {stats.their_avg_length} 字"
            f"    我的短回复(≤3字) {stats.my_short_reply_ratio:.0%}，含表情 {stats.my_emoji_rate:.0%}"
        )
        if stats.their_opaque_ratio >= 0.3:
            # 这条很重要：语音/图片占比高时，"TA 话少"多半是我们看不见，不是 TA 冷淡
            lines.append(
                f"  [!] TA 有 {stats.their_opaque_ratio:.0%} 的消息是语音/图片/文件，"
                f"内容看不到 —— 画像对 TA 的覆盖不完整"
            )
            if stats.their_untranscribed_voice:
                lines.append(
                    f"      其中 {stats.their_untranscribed_voice} 条语音没转写："
                    f"在微信里点开这个聊天，微信转完再同步一次就能补上"
                )
    return "\n".join(lines)


def render_user_profile(profile: UserProfile) -> str:
    """我自己的画像。"""
    lines: list[str] = []
    lines += _head("我的画像", f"版本 {profile.version} · {_time(profile.updated_at)}")
    lines.append(
        f" 证据  {profile.contacts_analyzed} 个联系人 · {profile.facts_used} 条关于我的事实 · "
        f"{profile.style.messages} 条我发的消息    可信度 {profile.confidence_label}"
    )
    lines.append("")

    style = profile.style
    lines.append("【风格】代码数的")
    lines.append(
        f"  平均句长 {style.avg_length} 字；短回复(≤3字) {style.short_reply_ratio:.0%}；"
        f"含表情 {style.emoji_rate:.0%}；发问 {style.question_rate:.0%}"
    )
    if style.particles:
        lines.append("  常用语气词：" + "、".join(f"{w}({n})" for w, n in style.particles))
    if style.phrases:
        lines.append("  常说的话：" + "、".join(f"「{w}」×{n}" for w, n in style.phrases))
    lines.append("")

    lines.append("【特点】")
    lines += _bullets(
        f"{trait.statement}    (支撑 {trait.support} · {trait.confidence_label})"
        for trait in profile.traits
    )
    lines.append("")

    lines.append("【我不接受的】")
    lines += _bullets(profile.boundaries)
    lines.append("")

    lines.append("【对不同人的口径】")
    if not profile.tones:
        lines.append("  （暂无）")
    for tone in profile.tones:
        avg = f"平均 {tone.avg_length} 字" if tone.avg_length else "暂无数据"
        lines.append(f"  ● {tone.relation_type}  {avg}")
        if tone.description:
            lines.append(f"      {tone.description}")
        if tone.sample_contacts:
            lines.append("      涉及：" + "、".join(tone.sample_contacts))
    return "\n".join(lines)


def render_profile_list(profiles) -> str:
    """`list` 子命令用的一行一张表。"""
    if not profiles:
        return "还没有任何画像。先跑：python -m src.interfaces.cli.profile_cli refresh 某人"
    lines = ["已建画像的联系人："]
    for profile in profiles:
        tag = "[群]" if profile.is_group else ""
        lines.append(
            f"  {profile.display_name}{tag}  版本 {profile.version}  "
            f"{profile.evidence_messages} 条消息 / {profile.evidence_facts} 条事实  "
            f"可信度 {profile.confidence_label}  更新于 {_time(profile.updated_at)}"
        )
        if profile.basic_facts:
            lines.append(f"      {profile.basic_facts[0].statement}")
    return "\n".join(lines)
