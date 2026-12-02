# src/interfaces/cli/bot_cli.py
"""假消息入口 —— 把一句话当成企业微信发过来的，走一遍完整链路。

**它是第二步（真接智能机器人）的替身。** 真接上的时候，换掉的只有两头：

    从哪儿拿这句话   WebSocket 的 message.text 事件  ->  现在的 sys.argv
    回什么到哪儿去   流式回复                        ->  现在的 print

中间从"解析这句话"到"出几条候选"是一整段同一份代码 —— 所以先在命令行上把它跑顺，
接真通道的时候就只剩收发两个动作要写。

跑法（项目根目录）::

    .venv/bin/python -m src.interfaces.cli.bot_cli "帮我回复 小红 关于 借钱"
    .venv/bin/python -m src.interfaces.cli.bot_cli --no-ask "帮我回复 小红"   # 不调写回复的模型

`--no-ask` 是**最省钱的那一档**：走到"材料备齐了没"为止就停，把认的是谁、备了什么料
原样打出来。留着它是因为**认错人比模型写得不好更常见，也更容易悄悄溜过去** ——
先看一眼它认的是谁，再决定要不要花那一次调用的钱。这一档不写 `job_run` 流水
（没问过写回复的模型的一行记上去，在任务流水里看着像"跑失败了"）。
**注意**：配了嵌入时，备料那一步仍会按要回的话检索一次记忆 —— 那一次嵌入是花钱的，
也会记进调用流水（`llm_call`），只是比写候选便宜得多。

跟真入口一样，先过 `CommandRouter`：不是「帮我回复 …」就不打开回复 stack ——
旅游回「还没接」占位，其余回固定句式，都不花钱。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from src.application.dtos.reply_result import ReplyAdvice, ReplyBrief
from src.application.use_cases.command_router import (
    REPLY,
    TRAVEL,
    TRAVEL_PLACEHOLDER,
    unknown_text,
)
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.reply_command import USAGE, parse_command, split_known_name
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.application.use_cases.run_record import REPLY_RUN_KIND, finish_run, start_run
from src.infrastructure.config import DEFAULT_DB_PATH, load_config, missing_key_hint
from src.interfaces.bot.router_factory import build_command_router
from src.interfaces.stacks.reply import build_reply_stack, resync_session
from src.interfaces.views.bot_reply import render_bot_reply
from src.interfaces.views.prompt_dump import render_prompt
from src.interfaces.views.usage import render_usage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="假消息入口：把一句话当成企业微信发来的，看机器人会回什么"
    )
    parser.add_argument("text", help="就当你发给机器人的那句，如「帮我回复 小红 关于 借钱」")
    parser.add_argument("--no-ask", action="store_true",
                        help="只解析 + 备料，不调写回复的模型（配了嵌入仍会花一次嵌入调用）")
    parser.add_argument("--no-sync", action="store_true", help="不先拉新消息，只用本地已有记录")
    parser.add_argument("--resync", type=int, default=DEFAULT_RESYNC_WINDOW, metavar="N",
                        help=f"回答前重拉最近 N 条消息（默认 {DEFAULT_RESYNC_WINDOW}，0 = 只增量拉新的）")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT,
                        help=f"给几条候选（默认 {DEFAULT_COUNT}）")
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT,
                        help=f"带多少条最近对话当上下文（默认 {DEFAULT_CONTEXT}）")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    parser.add_argument("--show-prompt", action="store_true", help="打印喂给模型的 prompt（调试用）")
    return parser


def _describe(brief: ReplyBrief) -> str:
    """免费那一档回显的东西：认的是谁、备了什么料。"""
    if brief.needs_clarification:
        return f"撞名了，候选：{'、'.join(brief.candidates)}"
    if brief.blocked:
        return f"走不通：{brief.blocked_reason}"
    parts = [
        f"认到「{brief.contact}」",
        "库里没这个人（按生人处理）" if not brief.known else f"待回 {len(brief.waiting)} 条",
        f"上下文 {len(brief.context)} 条",
        "有画像" if brief.profile is not None else "没画像",
    ]
    if brief.memory is not None:
        parts.append(f"记忆 {len(brief.memory.items)}/{brief.memory.total} 条")
    return "，".join(parts)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    print(f"[收到] {args.text.strip()}")

    # 跟真入口同一张规则表 + 同一个入口那一档模型：不是回复请求就不打开回复 stack。
    # 这样在命令行上看到的反应，就是手机上会看到的反应。
    config = load_config(args.config)
    decision = build_command_router(config).route(args.text)
    print(f"[路由] {decision.intent}（{decision.source}：{decision.reason}）")
    if decision.intent == TRAVEL:
        print(f"\n[机器人会回]\n{TRAVEL_PLACEHOLDER}")
        return 0
    if decision.intent != REPLY:
        print(f"\n[机器人会回]\n{unknown_text()}")
        return 1

    with build_reply_stack(
        args.db, account=args.account, executable=args.executable, config_path=args.config
    ) as stack:
        if not args.no_ask and not stack.config.llm_ready:
            print(missing_key_hint(), file=sys.stderr)
            return 2

        # 拆句用入口那一次读出来的结果（读不出来就死表再试一遍）
        command = decision.command or parse_command(args.text)
        if not command.ok:
            # 没听懂：不调写回复的模型，直接把句式回给用户 —— 企业微信那边这一句就是一条气泡
            print(f"\n[机器人会回]\n{USAGE}")
            return 1
        how = "模型" if decision.source == "llm" else "规则"
        print(f"[解析/{how}] 问「{command.name}」"
              + (f"，重点「{command.focus}」" if command.focus else "（没说重点）"))

        run_id: int | None = None
        error = ""
        detail: dict[str, object] | None = None
        try:
            # 先认人：认出来才能只同步这一个会话（回答前把最新的话拉下来）
            resolution = stack.reply.lookup(command.name)
            match = resolution.match
            said = ""
            if match is not None:
                session = match.session
                tag = "（群聊）" if match.session.is_group else ""
                print(f"[匹配] {command.name} -> {match.session.display_name}{tag}  ({match.reason})")
                # 名字后面粘着原话：「回复小林你好高冷哦」-> 后截当要回的那句
                if not command.focus:
                    _, said = split_known_name(command.name, match.session.display_name)
                    if said:
                        print(f"[拆分] 名字后面的「{said}」当作要回的那句")
                if not args.no_sync:
                    note = resync_session(stack, session, args.resync)
                    if note:
                        print(note, file=sys.stderr if note.startswith("[!]") else sys.stdout)

            brief = stack.reply.prepare(
                command.name, resolution=resolution, said=said,
                focus=command.focus, context=args.context,
            )

            if args.no_ask:
                print(f"\n[备料] {_describe(brief)}")
                if not brief.ready:
                    print(f"\n[机器人会回]\n{render_bot_reply(ReplyAdvice(brief=brief))}")
                return 0 if brief.ready else 1

            # 这一行流水从**认人之前**就开始记（跟 reply_cli 一样）：认错了、没东西可回
            # 这些"没跑成"的情况也占了一行，而且要答得出为什么
            run_id = start_run(stack.run_log, REPLY_RUN_KIND, at=datetime.now())
            if not brief.ready:
                error = brief.blocked_reason or "名字匹配到多个会话，没敢猜是谁"
                detail = ReplyAdvice(brief=brief).to_detail()
                print(f"\n[机器人会回]\n{render_bot_reply(ReplyAdvice(brief=brief))}")
                return 1

            if args.show_prompt:
                print(f"\n{render_prompt(brief, args.count)}\n")

            advice = stack.reply.advise(brief, count=args.count)
            detail = advice.to_detail()
            print(f"\n[机器人会回]\n{render_bot_reply(advice)}")

            usage = render_usage((stack.client,))
            if usage:
                print(f"\n{usage}")
            # 只说明原因、没给候选是**有意的结果**，不是失败 —— 退出码要分开
            return 0 if (advice.ok or advice.declined) else 1
        except BaseException as exc:
            # 炸在哪也要留在那一行里，然后再抛
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            if run_id is not None:
                finish_run(stack.run_log, run_id, REPLY_RUN_KIND, at=datetime.now(),
                           error=error, detail=detail)


if __name__ == "__main__":
    raise SystemExit(main())
