# src/interfaces/views/reply_advice.py
"""把回复建议渲染成给人看的样子。

跟画像卡同一个原则：**先看这张建议值不值得信，再看建议本身**。所以开头第一行是
"材料用了谁的画像"，而不是直接甩三条回复。

候选该多长，由模型按这段对话和要说的事自己判断 —— 命令行只把字数标出来，不拿
平均句长去卡它。原来那条"比你平时长得多"的提醒已经去掉了：有时候就是要发一段长的，
平均句长不是上限。
"""

from __future__ import annotations

from src.application.dtos.reply_result import ReplyAdvice
from src.domain.entities.chat_message import SenderRole
from src.domain.entities.reply_suggestion import AdviceBasis

from src.interfaces.views.layout import clip as _clip, duration, head as _head


def render_reply_advice(
    advice: ReplyAdvice, *, show_conversation: bool = False
) -> str:
    brief = advice.brief
    lines: list[str] = []
    lines += _head(f"怎么回「{brief.contact or brief.asked_for}」", f"依据：{advice.basis.label}")
    if brief.memory is not None:
        # 记忆是这次新加的一格：带了哪些、砍了几条，摆在最前面 ——
        # 这条建议"值不值得信"跟它看了多少东西是同一件事
        lines.append(f"【记忆】{brief.memory.describe()}")
    lines.append("")

    if show_conversation and brief.context:
        lines.append("【最近这段对话】")
        for message in brief.context:
            who = "我" if message.sender_role is SenderRole.USER else (message.sender_name or brief.contact)
            lines.append(f"  [{message.timestamp:%m-%d %H:%M}] {who}: {_clip(message.content)}")
        lines.append("")

    if brief.waiting:
        lines.append(f"【对方在等我回（{len(brief.waiting)} 条）】")
        for message in brief.waiting:
            lines.append(f"  [{message.timestamp:%m-%d %H:%M}] {_clip(message.content)}")
        lines.append("")
    if brief.said:
        lines.append(f"【要回的那句】{_clip(brief.said, 200)}")
        lines.append("")

    if advice.refusal:
        # 这不是失败 —— 是模型对某个说法的否决。放在候选前面，别让人以为它偷懒了
        lines.append("【这个说法不行，换个方向】")
        lines.append(f"  {advice.refusal}")
        lines.append("")

    if not advice.suggestions:
        lines.append("（这次没有候选回复）")
    else:
        lines.append(f"【候选 {len(advice.suggestions)} 条】")
        for index, item in enumerate(advice.suggestions, start=1):
            lines.append(f"  {index}. {item.text}")
            lines.append(f"     （{item.length} 字）")
            if item.why:
                lines.append(f"     凭什么：{item.why}")
            lines.append("")

    if advice.basis is AdviceBasis.NONE and advice.suggestions:
        lines.append("[!] 这次没有任何画像兜底，纯粹是模型对着这一句话写的 —— 采纳前多看一眼")
        lines.append("")

    for warning in advice.warnings:
        lines.append(f"[提醒] {warning}")
    if advice.elapsed_ms:
        lines.append(f"[模型] {advice.model}，用时 {duration(advice.elapsed_ms)}")
    return "\n".join(lines).rstrip()


__all__ = ["render_reply_advice"]
