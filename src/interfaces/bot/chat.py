# src/interfaces/bot/chat.py
"""闲聊那条链的入口壳 —— 收到一句话，交给 `ChatReplyUseCase`，把回答发回去。

**它跟 `answer.py`（回复链那个壳）是并列的**，不是它的分支：路由把句子判成
`unknown` 之后才走到这儿，判成 reply / travel 的一个字都不会进来。

两条规矩：

1. **没配模型 key 就退回那句老死文本**，不装作答了 —— 这一条链的全部能力都在模型上，
   没有本地兜底可退。原来那句"没听出你要做哪件事…"留着就是干这个的。
2. **答不出来也照实说**（模型超时 / 返回空），并把原因写进流水。闲聊这条路上
   "我答不上来"是正常结果，不该编一段话糊过去。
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
from src.application.use_cases.run_record import CHAT_RUN_KIND, finish_run, start_run
from src.interfaces.stacks.chat import ChatStack

# 这一条链的入口：给一个装配好的闲聊栈（没配 key 的进程也能给，壳自己会判）
ChatOpen = Callable[[], ChatStack]

# 答不上来时发的那句。**不假装是答案**，也不用技术名词（用户看不懂"超时"）
CHAT_FAILED_TEXT = "我这边没答上来，再问一次试试？"


def handle_chat(
    inbound: InboundMessage,
    open_chat: ChatOpen,
    *,
    route=None,
    progress: ProgressReporter | None = None,
) -> OutboundMessage:
    """把用户那句话答了。**只在路由判成 unknown 之后被调用。**"""
    with open_chat() as stack:
        if not stack.config.llm_ready:
            # 没 key：这条路起不来。**说清是缺 key**，别回那句「没听出你要做哪件事」
            # —— 用户会对着同一句话重试十遍，还以为是自己没说清楚。
            # **不再额外发一条 FAILED 进度**（2026-11-01）：下面这句最终回复说的是
            # 同一件事，OpenClaw 那边会把进度和最终文各发一遍，用户收到两条一样的。
            return OutboundMessage.reply(
                "没配模型 key（config.toml 的 `[llm] api_key`），这句答不了。",
                inbound, OUT_USAGE,
            )

        # 这一轮也记一行流水（kind=chat）：问了什么、答了什么、调没调工具
        run_id = start_run(stack.run_log, CHAT_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] | None = None
        try:
            reply = stack.chat.answer(inbound.text, channel=inbound.channel)
            detail = reply.to_detail()
            # **"为什么走这条"也要落下来**（2026-10-22 加）：入口那一档判成 unknown
            # 才会进来，可判成 unknown 的**原始理由**（和它原样吐的 json）以前只活在
            # 内存里 —— 回头查"怎么没走搜记忆"就只剩猜。
            if route is not None:
                detail["route"] = route.to_detail()
                if route.parse_trace:
                    detail["parse"] = route.parse_trace
            if reply.ok:
                return OutboundMessage.reply(reply.answer, inbound)
            error = reply.blocked_reason or "模型没返回内容"
            # 只回这一句最终文 —— 以前还要先发一条同文案的 FAILED 进度，
            # OpenClaw 那边等于把同一句话发两遍（2026-11-01 修）。
            return OutboundMessage.reply(CHAT_FAILED_TEXT, inbound)
        except BaseException as exc:
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            finish_run(
                stack.run_log, run_id, CHAT_RUN_KIND,
                at=datetime.now(), error=error, detail=detail,
            )


__all__ = ["CHAT_FAILED_TEXT", "ChatOpen", "handle_chat"]
