# src/interfaces/views/prompt_dump.py
"""把真正喂给模型的那份原文原样打出来 —— 只给调试用。

"能不能信这几条建议，先看它到底看到了什么" 对两个入口（命令行、企业微信）是
同一件事，所以这份原文的排法**只有一份**。以前它长在 `reply_cli` 里当私有函数，
多一个入口就要多抄一遍。

分层上 interfaces 是最外层，可以直接拿 infrastructure 的东西 —— 这里就是要
"看得见原文"，中间再包一层反而看不到。
"""

from __future__ import annotations

from src.application.dtos.reply_result import ReplyBrief
from src.infrastructure.adapters.llm.prompt_templates import (
    build_reply_system,
    build_reply_user,
)


def render_prompt(brief: ReplyBrief, count: int) -> str:
    return (
        "──────── 喂给模型的原文 ────────\n"
        "[system]\n"
        f"{build_reply_system(count)}\n"
        "\n"
        "[user]\n"
        f"{build_reply_user(brief)}\n"
        "──────── 原文结束 ────────"
    )


__all__ = ["render_prompt"]
