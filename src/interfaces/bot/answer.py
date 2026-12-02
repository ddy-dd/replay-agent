# src/interfaces/bot/answer.py
"""一句话进、一段话出 —— 两个入口共用的回复链。

命令行（`bot_cli`）为了把「认的是谁、备了什么料」一步步打出来，自己走了一遍；
**真接企业微信 / OpenClaw 的时候不能再走第二遍** —— 那边只要一段最终文字，中间
那些调试信息反而是噪音。所以这条链在这里收成一份：

    解析这句话 -> 认人 -> 重拉这个会话 -> 备料 -> 问模型 -> 排版成气泡文

`handle_text` 收的是 `InboundMessage`，交回 `OutboundMessage`：入口叫什么、消息
id 是多少、是不是群，都跟着带进来，记账时能看出这一轮走的是哪一端。**回复意图
的判断仍然在 `parse_command` 里**，这里不按 `channel` 猜任何事。

`handle_text` **自己不建依赖**：传进来的 `open_stack` 是个工厂，返回一个装好的
`ReplyStack`（它就是上下文管理器）。这么绕一层是为了：每次回答用一个**全新的**
stack（它连着 SQLite）。企业微信那边这条链是丢进线程里跑的，不能跟别的那条共用连接。

`answer_text(text, ...)` 是给还没升级的调用方留的兼容壳：包一个 `channel="cli"`
的 `InboundMessage`，只把文字取回来。新的入口应该直接调 `Dispatcher`。

**解析走 `parse_command`，规则优先**：显式句式先由死表拆；规则拆不出名字、且配了
`[parser]` 时才补一次模型。连规则和模型都拆不出来，就回 `USAGE` —— 那句话**不会调
写回复的模型、也不写流水**（解析那一次可能是免费的，记在调用流水里，但不占
`job_run` 一行）。

**进度是旁路**：`progress` 传进来就按步骤发（拆句、记忆、出候选、失败），同时记进
`job_run.detail_json.progress`。发送失败不影响最终答案。

**重拉失败要说**：本地已有的照样能答，但答的是旧账 —— 那句 `[!]` 会留在
气泡最上面。拉成功的那行「拉取 N 条」不带，手机上只是噪音。
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from src.application.dtos.chat_entry import (
    CHANNEL_CLI,
    OUT_USAGE,
    InboundMessage,
    OutboundMessage,
)
from src.application.dtos.progress import FAILED, MEMORY, PARSED, TOOL, VALIDATED
from src.application.dtos.reply_result import ReplyAdvice, ToolTrace
from src.application.use_cases.command_router import RouteDecision
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.reply_command import (
    USAGE,
    parse_command,
    split_known_name,
)
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.application.use_cases.run_record import REPLY_RUN_KIND, finish_run, start_run
from src.domain.services.memory import MemoryMode
from src.interfaces.stacks.reply import ReplyStack, resync_session
from src.interfaces.views.bot_reply import render_bot_reply

OpenStack = Callable[[], ReplyStack]


def _with_warnings(warnings: list[str], body: str) -> str:
    return "\n".join([*warnings, body]) if warnings else body


def _emit(progress: ProgressReporter | None, stage: str, text: str) -> None:
    if progress is not None:
        progress.emit(stage, text)


def handle_text(
    inbound: InboundMessage,
    open_stack: OpenStack,
    *,
    sync: bool = True,
    resync: int = DEFAULT_RESYNC_WINDOW,
    count: int = DEFAULT_COUNT,
    context: int = DEFAULT_CONTEXT,
    progress: ProgressReporter | None = None,
    route: RouteDecision | None = None,
) -> OutboundMessage:
    """把入口递进来的一句话，变成机器人该回的那一段文字。

    入口的差异（企业微信 / OpenClaw / 命令行）只在 `inbound.channel` 和那几个
    id 里；回复链本身不按入口分叉。`route` 只是带进来记进流水，**不参与判断** ——
    路由已经在 `Dispatcher` 做完了，这里不重新猜。
    """
    with open_stack() as stack:
        # **拆句不再问模型**：入口那边（`CommandRouter`）已经用一次调用读全了
        # "走哪条链 + 替谁、关于什么"，这里直接用；它没读出来的，死表再试一遍。
        # `trace` 只为了让后台能看见"这一句是谁拆的、模型原样说了什么"。
        trace: dict[str, object] = {}
        if route is not None and route.command is not None:
            command = route.command
            if route.parse_trace:
                trace.update(route.parse_trace)
        else:
            command = parse_command(inbound.text, trace)
        if not command.ok:
            _emit(progress, PARSED, "这句没太听懂，我换个方式问")
            return OutboundMessage.reply(USAGE, inbound, OUT_USAGE)
        _emit(progress, PARSED, f"看懂了，问的是「{command.name}」")

        # 一行流水从**认人之前**就开始记：认错了、没东西可回也占一行，而且要答得出为什么
        run_id = start_run(stack.run_log, REPLY_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] | None = None
        answer = ""
        # 入口这一层自己攒的提醒（目前是"拉新消息失败"）。**要在 try 外面**：
        # 认人那一步炸了，finally 里也要读得到它。
        warnings: list[str] = []
        try:
            resolution = stack.reply.lookup(command.name)
            match = resolution.match
            said = ""
            if match is not None:
                session = match.session
                # 名字后面直接粘着原话（「回复小林你好高冷哦」）时，用认出来的
                # 联系人名把它切开 —— 后半截就是对方说的那句。**只在没给重点时切**：
                # 「关于借钱」那半截是话题，不是原话。
                if not command.focus:
                    _, said = split_known_name(command.name, match.session.display_name)
                if sync:
                    note = resync_session(stack, session, resync)
                    # 正常的「拉取 N 条」不上手机；拉失败必须说
                    if note.startswith("[!]"):
                        warnings.append(note)

            brief = stack.reply.prepare(
                command.name,
                resolution=resolution,
                said=said,
                focus=command.focus,
                context=context,
            )
            # 记忆是 prepare 里取好的：到这一步已经知道带了几条，先报给用户，
            # 再去花那一次写候选的模型调用。
            memory = brief.memory
            if memory is not None and memory.items:
                how = (
                    "相关的旧事"
                    if memory.mode is MemoryMode.RECALL
                    else "最近的旧事"
                )
                _emit(progress, MEMORY, f"找到 {len(memory.items)} 条{how}")
            if not brief.ready:
                # 群聊 / 名字撞车是**有意的收手**，不是故障：原因在 detail 里，
                # `error` 只给真异常（见 ports/job_run_log.py 的约定）。
                detail = ReplyAdvice(brief=brief).to_detail()
                answer = _with_warnings(warnings, render_bot_reply(ReplyAdvice(brief=brief)))
                return OutboundMessage.reply(answer, inbound)

            def on_tool(trace: ToolTrace) -> None:
                if trace.error:
                    _emit(progress, TOOL, "查记忆没成，我按现有材料写")
                else:
                    _emit(progress, TOOL, f"查了一下记录，找到 {trace.returned} 条")

            advice = stack.reply.advise(brief, count=count, on_tool=on_tool)
            detail = advice.to_detail()
            answer = _with_warnings(warnings, render_bot_reply(advice))
            if advice.ok or advice.declined:
                _emit(progress, VALIDATED, "候选写好了，正在排版")
            else:
                # 模型什么都没交回来（超时 / 返回不合法）才算这一轮炸了
                error = "；".join(advice.warnings) or "模型一条候选都没给"
                _emit(progress, FAILED, "这次没写出候选，我把原因说清楚")
            return OutboundMessage.reply(answer, inbound)
        except BaseException as exc:
            # 炸在哪也要留在那一行里，然后再抛
            error = f"{type(exc).__name__}：{exc}"
            _emit(progress, FAILED, f"这一步没成：{type(exc).__name__}")
            raise
        finally:
            # 后台那一页要看到**整条链**：你发来的原话、谁拆的（模型 / 死表）、
            # 最后回给你的那段文字。报告本身仍然由 ReplyAdvice 决定，这里只往上添。
            record = dict(detail or {})
            record["input"] = inbound.text
            record["parse"] = trace
            record["answer"] = answer
            # 入口这一层攒的提醒（"拉新消息失败"）也要进流水：手机上看到了，
            # 后台只留 advice 那份就会漏掉它。
            if warnings:
                record["warnings"] = [*(record.get("warnings") or []), *warnings]
            # 入口元数据只用来记账/排错；业务链不拿它猜意图。
            record["channel"] = inbound.channel
            record["chat_id"] = inbound.chat_id
            record["sender_id"] = inbound.sender_id
            record["message_id"] = inbound.message_id
            if route is not None:
                record["route"] = route.to_detail()
            if progress is not None:
                record["progress"] = progress.to_detail()
            finish_run(
                stack.run_log,
                run_id,
                REPLY_RUN_KIND,
                at=datetime.now(),
                error=error,
                detail=record,
            )


def answer_text(
    text: str,
    open_stack: OpenStack,
    *,
    sync: bool = True,
    resync: int = DEFAULT_RESYNC_WINDOW,
    count: int = DEFAULT_COUNT,
    context: int = DEFAULT_CONTEXT,
) -> str:
    """兼容壳：给还没升级到 `InboundMessage` 的调用方，只取回最终文字。"""
    return handle_text(
        InboundMessage(channel=CHANNEL_CLI, text=text),
        open_stack,
        sync=sync,
        resync=resync,
        count=count,
        context=context,
    ).text


__all__ = ["OpenStack", "answer_text", "handle_text"]
