# src/interfaces/views/bot_reply.py
"""把回复建议渲染成**发到手机上的那几行**。

跟 `reply_advice.py` 是同一个意思的两种排法，**不能共用一个**：

- 那边是终端，可以用框线、缩进、`[提醒]`；这边是微信里的一个气泡，
  多一个空格都嫌挤，而且太长会被折叠。
- 那边默认给你看**材料**（最近这段对话、对方在等什么）；这边你已经在手机上看着
  那段对话了，再抄一遍纯属浪费地方。

所以这里只留三样：**问的是谁、几条候选、候选本身**。凭什么、字数、材料的窟窿
（没画像、对方消息看不见、记忆没带全）都不上手机 —— 它们在后台那一轮
（`job_run.detail_json`）和 `reply_cli` 里原样留着。手机气泡越短，越不容易被微信折叠；
那条记忆索引 / 事实条数的统计尤其不该出现在这里。

**不用 markdown。** 流式回复是支持 markdown 的，但候选回复本身可能带 `*` `_` `#`
（人说话就长这样），标点一多就容易渲染成怪东西。纯文本在哪都不会出错。
"""

from __future__ import annotations

from src.application.dtos.reply_result import ReplyAdvice


def render_bot_reply(advice: ReplyAdvice) -> str:
    brief = advice.brief
    who = brief.contact or brief.asked_for or "对方"

    # 认错人比多问一句糟糕得多 —— 所以撞名/查无此人这两种，**排在建议前面**，
    # 并且不显示任何候选回复（这种时候压根没生成）
    if brief.needs_clarification:
        lines = [f"「{brief.asked_for or who}」撞上好几个会话，我不敢猜是哪个 —— 换更完整的名字："]
        lines += [f"  {index}. {name}" for index, name in enumerate(brief.candidates, start=1)]
        return "\n".join(lines)
    if brief.blocked:
        return f"【{who}】这条走不通：\n{brief.blocked_reason}"

    head = f"【{who}】"
    head += f"{len(advice.suggestions)} 条可以试试" if advice.suggestions else "没写出候选"
    lines = [head]
    if brief.focus:
        # 把你点的题回显一次：解析错了（人对了、事不对）在这一行就能看出来，
        # 不用等读完整段建议才发现答偏了
        lines.append(f"重点：{brief.focus}")
    lines.append("")

    if advice.refusal:
        # 这不是失败，是模型对某个说法的否决 —— 摆在候选前面，别让人以为它偷懒了
        lines.append("【这个说法不行，换个方向】")
        lines.append(advice.refusal)
        lines.append("")

    if not advice.suggestions:
        if not advice.refusal:
            lines.append("这次一条都没写出来（不是出错）—— 再问我一次试试。")
    else:
        for index, item in enumerate(advice.suggestions, start=1):
            lines.append(f"{index}. {item.text}")
    return "\n".join(lines).strip()


__all__ = ["render_bot_reply"]
