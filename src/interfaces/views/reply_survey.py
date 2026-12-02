# src/interfaces/views/reply_survey.py
"""题面普查报告 —— 花钱之前先看清楚有多少题。

排版上只做一件事：**把"能出的题"和"真能跑的题"分开摆在脸上**。群聊的题抽得出来、
跑不通（回复链挡群聊），合在一起算会让人照着一个虚的数去安排基线。
"""

from __future__ import annotations

import json

from src.application.dtos.reply_survey_result import SurveyReport, SurveyRow
from src.application.use_cases.reply_eval import (
    SKIP_BAD_ANSWER,
    SKIP_EMPTY_STIMULUS,
    SKIP_NO_REPLY,
)

DEFAULT_ROWS = 20

# 报告里那一栏地方小，长名字摆不下。**认不出来就用原名** —— 以后加了一类，
# 它会带着全名出现在这里，而不是悄悄消失。
_SHORT = {
    SKIP_NO_REPLY: "没回",
    SKIP_BAD_ANSWER: "答不了",
    SKIP_EMPTY_STIMULUS: "空的",
}


def render_survey_report(report: SurveyReport, *, show_rows: int = DEFAULT_ROWS) -> str:
    lines = ["[题面] " + _headline(report)]

    if not report.rows:
        lines.append("      本地一条消息都没有 —— 先跑一次同步（src.main 或 reply_cli 都会拉）")
        return "\n".join(lines)

    lines.append("      空心 " + _blind_line(report))
    if report.skip_counts:
        parts = "、".join(f"{kind} {count}" for kind, count in report.skip_counts)
        lines.append(f"      挖废 {sum(c for _, c in report.skip_counts)} 处：{parts}")

    lines.append("")
    lines.append(f"──── 题最多的 {min(show_rows, len(report.rows))} 个聊天 ────")
    lines.extend(_row_line(row) for row in report.rows[:show_rows])
    if len(report.rows) > show_rows:
        lines.append(f"      …… 还有 {len(report.rows) - show_rows} 个聊天没列出来")

    worth = report.worth_opening
    if worth:
        lines.append("")
        lines.append("──── 该去点开的（空心题最多）────")
        lines.extend(_worth_line(row) for row in worth[:show_rows])
        lines.append(
            "      语音转写是后到的：在微信里点开这几个聊天，"
            "再跑一次 python -m src.main --resync-days 7，题面才会由 [语音] 变成真的话"
        )
    return "\n".join(lines)


def render_survey_json(report: SurveyReport, *, indent: int = 2) -> str:
    """给机器看的一份 —— 主要是**跟下次普查对着比**（题面是在变的：转写回来了、
    又聊了新的）。"""
    return json.dumps(
        {
            "scanned": report.scanned,
            "empty": report.empty,
            "history": report.history,
            "summary": {
                "questions": report.questions,
                "runnable": report.runnable,
                "group_questions": report.group_questions,
                "blind": report.blind,
                "skips": {kind: count for kind, count in report.skip_counts},
            },
            "rows": [
                {
                    "session_id": row.session_id,
                    "contact": row.contact,
                    "is_group": row.is_group,
                    "messages": row.messages,
                    "questions": row.questions,
                    "runnable": row.runnable,
                    "blind": row.blind,
                    "skips": {kind: count for kind, count in row.skips},
                    "last_at": row.last_at.isoformat() if row.last_at else None,
                }
                for row in report.rows
            ],
        },
        ensure_ascii=False,
        indent=indent,
    )


# ---------------------------------------------------------------- 内部

def _headline(report: SurveyReport) -> str:
    parts = [f"扫了 {report.scanned} 个聊天（每个往回看 {report.history} 条消息）"]
    if report.group_questions:
        # 群里那些题**抽得出来、跑不出来**，两个数就得分着说；不差这一个数的时候
        # 就不啰嗦（"能出 364 道，真能跑 364 道"这种话只会让人多读一遍）
        parts.append(
            f"能出 {report.questions} 道题，其中群聊 {report.group_questions} 道跑不通"
            f"（回复链挡群聊）—— 真能跑 {report.runnable} 道"
        )
    else:
        parts.append(f"能出 {report.questions} 道题")
    if report.empty:
        # 不数出来的话，"扫了 18 个"跟底下只有 12 行对不上，像是丢了几个
        parts.append(f"另有 {report.empty} 个聊天一条消息都没有")
    return "；".join(parts)


def _blind_line(report: SurveyReport) -> str:
    if not report.blind:
        return "0 道（每个题面都有真的话可看）"
    return (
        f"{report.blind} 道 —— 对方那几句全是语音/图片，内容我们看不到；"
        f"这几道照样能跑，但分数要单独看"
    )


def _row_line(row: SurveyRow) -> str:
    """一行一个聊天。**不做对齐**（`<12` 那种）：中文是双宽，按字符数补空格补出来
    的列看着是歪的，还不如就用分隔号隔开。"""
    blind = f"（空心 {row.blind}）" if row.blind else ""
    parts = [f"{row.questions} 道{blind}"]
    if row.skips:
        parts.append(f"挖废 {_skips(row)}")
    parts.append(f"聊天 {row.messages} 条")
    if row.last_at:
        parts.append(f"最近 {row.last_at:%m-%d %H:%M}")
    return f"  · {_name(row)}　{' · '.join(parts)}"


def _worth_line(row: SurveyRow) -> str:
    return (
        f"  · {_name(row)}　空心 {row.blind} / 共 {row.questions} 道"
        f" · 聊天 {row.messages} 条"
    )


def _name(row: SurveyRow) -> str:
    return row.contact + ("（群）" if row.is_group else "")


def _skips(row: SurveyRow) -> str:
    return f"{row.skip_total}（" + " / ".join(
        f"{_SHORT.get(kind, kind)} {count}" for kind, count in row.skips
    ) + "）"


__all__ = ["render_survey_json", "render_survey_report"]
