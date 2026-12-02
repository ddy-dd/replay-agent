# src/interfaces/bot/memory.py
"""「搜记忆」那条链的入口壳 —— 用户点名要查某个人的记录时走这里。

路由已经把这个意思读出来了（`intent="memory"`，名字和"想知道什么"都在 `route.command` 里），
这里只负责：认人失败怎么回、查不到怎么回、查成了怎么发、这一轮怎么记流水。

**不跨链兜底**：查不到就说查不到，不转去闲聊、也不转去回复建议。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from src.application.dtos.chat_entry import (
    OUT_USAGE,
    InboundMessage,
    OutboundMessage,
)
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.run_record import MEMORY_RUN_KIND, finish_run, start_run
from src.interfaces.stacks.memory import MemoryStack

MemoryOpen = Callable[[], MemoryStack]

# 模型没读成 / 调用挂了时发的那句（**不假装是"没查到"** —— 那是两回事）
MEMORY_FAILED_TEXT = "我这会儿没查成（不是没记录，是这一下没成），再试一次？"


def handle_memory(
    inbound: InboundMessage,
    open_memory: MemoryOpen,
    *,
    route=None,
    progress: ProgressReporter | None = None,
) -> OutboundMessage:
    """按名字和"想知道什么"去查。**只在路由判成 memory 之后被调用。**"""
    name = route.command.name if route is not None and route.command is not None else ""
    question = route.command.focus if route is not None and route.command is not None else ""
    if not name:
        # 读出了"要查记忆"却没读全是谁 —— 问一句，别猜
        return OutboundMessage.reply("要查谁的记录？说个名字，比如「查一下 小林 喜欢吃什么」。", inbound, OUT_USAGE)

    with open_memory() as stack:
        if not stack.config.llm_ready:
            # 只回下面这句最终文：以前还要先发一条同意思的 FAILED 进度，
            # OpenClaw 那边会把两条都发进微信（2026-11-01 修）。
            return OutboundMessage.reply(
                "没配模型 key（config.toml 的 `[llm] api_key`），查不了记录。",
                inbound, OUT_USAGE,
            )

        run_id = start_run(stack.run_log, MEMORY_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] | None = None
        try:
            answer = stack.memory.ask(name, question=question)
            detail = answer.to_detail()
            # 记下"入口是怎么判成 memory 的"（理由 + 模型原样吐的 json）
            if route is not None:
                detail["route"] = route.to_detail()
                if route.parse_trace:
                    detail["parse"] = route.parse_trace
            if answer.needs_clarification:
                # 撞名：列候选，让你自己选（认错人比不回答严重得多）
                lines = ["名字对上了不止一个会话，先用更完整的名字再试："]
                lines += [f"  · {item}" for item in answer.candidates]
                return OutboundMessage.reply("\n".join(lines), inbound, OUT_USAGE)
            if answer.blocked_reason:
                error = answer.blocked_reason
                # 下面那句 `[!] 原因` 就是给用户看的最终文，不再先发一遍进度
                return OutboundMessage.reply(f"[!] {answer.blocked_reason}", inbound, OUT_USAGE)
            if not answer.ok:
                error = "模型没写出内容"
                return OutboundMessage.reply(MEMORY_FAILED_TEXT, inbound, OUT_USAGE)
            return OutboundMessage.reply(answer.answer, inbound)
        except BaseException as exc:
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            finish_run(
                stack.run_log, run_id, MEMORY_RUN_KIND,
                at=datetime.now(), error=error, detail=detail,
            )


__all__ = ["MEMORY_FAILED_TEXT", "MemoryOpen", "handle_memory"]
