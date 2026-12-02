# src/interfaces/cli/reply_cli.py
"""命令行入口：问 agent"这条消息我该怎么回"。

在项目根目录执行（用项目自带的解释器）::

    # 对方在等你回什么，库里知道 —— 直接问就行
    .venv/bin/python -m src.interfaces.cli.reply_cli 妈妈

    # 你自己把那句话拿过来
    .venv/bin/python -m src.interfaces.cli.reply_cli 妈妈 --said "她说周末回来吗"

    # 库里查不到的人（新加的联系人，或者你名字打错了）
    .venv/bin/python -m src.interfaces.cli.reply_cli 新同事 --said "在吗，方便说两句不"

    .venv/bin/python -m src.interfaces.cli.reply_cli 妈妈 --show-conversation   # 顺带打印最近对话
    .venv/bin/python -m src.interfaces.cli.reply_cli 妈妈 --show-prompt         # 打印喂给模型的原文

`--show-prompt` 是给调试用的：能不能信这几条建议，先看模型到底看到了什么。

**不重拉就会拿着过期的话回答。** 所以默认会先增量同步一次，`--no-sync` 关掉它。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.application.use_cases.run_record import REPLY_RUN_KIND, finish_run, start_run
from src.application.dtos.reply_result import ReplyAdvice, ReplyBrief
from src.infrastructure.config import DEFAULT_DB_PATH
from src.interfaces.cli.common import need_llm
from src.interfaces.stacks.reply import (
    ReplyStack,
    build_reply_stack,
    resync_session,
)
from src.interfaces.views.prompt_dump import render_prompt
from src.interfaces.views.reply_advice import render_reply_advice
from src.interfaces.views.usage import render_usage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="问 agent 该怎么回复某个联系人")
    parser.add_argument("name", help="联系人称呼，如 妈妈 / 老王")
    parser.add_argument("--said", default="",
                        help="要回的那句话；不填就用库里「对方在等我回」的内容")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help=f"给几条候选（默认 {DEFAULT_COUNT}）")
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT,
                        help=f"带多少条最近对话当上下文（默认 {DEFAULT_CONTEXT}）")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    parser.add_argument("--no-sync", action="store_true", help="不先拉新消息，只用本地已有记录")
    parser.add_argument("--resync", type=int, default=DEFAULT_RESYNC_WINDOW, metavar="N",
                        help=f"回答前重拉最近 N 条消息（默认 {DEFAULT_RESYNC_WINDOW}，0 表示只增量拉新消息）")
    parser.add_argument("--show-conversation", action="store_true", help="顺带打印最近这段对话")
    parser.add_argument("--show-prompt", action="store_true", help="打印喂给模型的 prompt（调试用）")
    return parser


def _print_prompt(brief: ReplyBrief, count: int) -> None:
    """把真正送出去的 prompt 原样打出来。排法在 views/prompt_dump.py —— 两个入口共用。"""
    print(f"\n{render_prompt(brief, count)}\n")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with build_reply_stack(
        args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
    ) as stack:
        if not need_llm(stack.config):
            return 2

        # 这一次问答也记一行流水（`job_run`）：问的是谁、材料齐不齐、模型给了什么。
        # 命令行上打完就滚没了，而"那天它怎么回的、用了哪一版画像"是回头要问的。
        run_id = start_run(stack.run_log, REPLY_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] | None = None
        try:
            # 先认人：认出来才能只同步这一个会话（回答前把最新的话拉下来）
            resolution = stack.reply.lookup(args.name)
            match = resolution.match
            if match is not None:
                session = match.session
                tag = "（群聊）" if match.session.is_group else ""
                print(f"[匹配] {args.name} -> {match.session.display_name}{tag}  ({match.reason})")
                if not args.no_sync:
                    note = resync_session(stack, session, args.resync)
                    if note:
                        # 拉失败那句是警告，别混进正常输出里
                        print(note, file=sys.stderr if note.startswith("[!]") else sys.stdout)

            brief = stack.reply.prepare(
                args.name, resolution=resolution, said=args.said, context=args.context
            )

            if brief.candidates:
                # **有意的收手，不是炸了**。原因已经写进 detail（`candidates`），
                # `error` 只留给真异常（见 ports/job_run_log.py 的约定）——
                # 写进来会让「任务流水」把它算进"炸了的那几轮"。
                detail = ReplyAdvice(brief=brief).to_detail()
                print(f"[!]「{args.name}」匹配到多个会话，用更完整的名字再试：", file=sys.stderr)
                for item in resolution.candidates:
                    print(f"      {item.session.display_name}  ({item.reason})", file=sys.stderr)
                return 1
            if brief.blocked:
                # 同上：群聊这类"这一版就不该往下走"是结果，不是故障。
                detail = ReplyAdvice(brief=brief).to_detail()
                print(f"[!] {brief.blocked_reason}", file=sys.stderr)
                return 1

            if args.show_prompt:
                _print_prompt(brief, args.count)

            advice = stack.reply.advise(brief, count=args.count)
            detail = advice.to_detail()
            print(render_reply_advice(advice, show_conversation=args.show_conversation))

            usage = render_usage((stack.client,))
            if usage:
                print(f"\n{usage}")
            if not (advice.ok or advice.declined):
                # 既没给候选、也没说明 = 模型那边什么都没回来（超时/返回不合法）。
                # 这才是这一轮的故障，要留在 `error` 里。
                error = "；".join(advice.warnings) or "模型一条候选都没给"
            # 只说明原因、没给候选是**有意的结果**，不是失败 —— 退出码要分开
            return 0 if (advice.ok or advice.declined) else 1
        except BaseException as exc:
            # 炸在哪也要留在那一行里（跟 daily 一个道理），然后再抛
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            finish_run(stack.run_log, run_id, REPLY_RUN_KIND, at=datetime.now(),
                       error=error, detail=detail)


if __name__ == "__main__":
    raise SystemExit(main())
