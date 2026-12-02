# src/interfaces/views/layout.py
"""命令行报告共用的排版零件：横线、表头、截断、耗时。

**为什么要单拎出来。** `profile_card` 和 `reply_advice` 原来各有一份一模一样的
`_rule` / `_head`（连宽度都是 64 —— 改一处另一处的边线就对不齐了）；`_clip` 更是
写了三份，**截断约定还互不相同**：有的留 limit 个字、有的留 limit-1 个字、有的
把原文长度也写进正文。同一个 `…` 在三个报告里三个意思，那不是排版风格，是抄歪了。
"""

from __future__ import annotations

WIDTH = 64


def rule(char: str = "─") -> str:
    return char * WIDTH


def head(title: str, subtitle: str = "") -> list[str]:
    """表头三行：粗线、标题（副标题靠右）、粗线。"""
    left = f" {title}"
    line = left + (f"  {subtitle}".rjust(WIDTH - len(left)) if subtitle else "")
    return [rule("═"), line, rule("═")]


def clip(text: str, limit: int = 80) -> str:
    """一行显示：先把换行和连续空白压成单个空格，再截到 limit 个字。

    截了就在末尾加 `…`，**加完总长不超过 limit**（给它留一个位置）。压空白是因为
    这些串要摆进一行里 —— 消息里的换行会把"一条一行"的报告撑散。
    """
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 1)].rstrip() + "…"


def duration(ms: int) -> str:
    """跑掉的时间。一分钟以内给到 0.1 秒，超过就换成"几分几秒"。"""
    seconds = ms / 1000
    if seconds < 60:
        return f"{seconds:.1f} 秒"
    return f"{int(seconds // 60)} 分 {seconds % 60:.0f} 秒"


def day(value, *, blank: str = "未知") -> str:
    return value.strftime("%Y-%m-%d") if value else blank


def minute(value, *, blank: str = "未知") -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else blank


__all__ = ["WIDTH", "clip", "day", "duration", "head", "minute", "rule"]
