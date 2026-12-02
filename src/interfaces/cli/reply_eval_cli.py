# src/interfaces/cli/reply_eval_cli.py
"""命令行入口：拿已知答案的对话，量"猜下一句"准不准。

在项目根目录执行（用项目自带的解释器）::

    # 先看抽到的是什么题（不花钱，一眼就能判断题目抽得对不对）
    .venv/bin/python -m src.interfaces.cli.reply_eval_cli 妈妈 --dry-run

    # 跑 20 条：每条 = 一次写候选 + 一次裁判打分
    .venv/bin/python -m src.interfaces.cli.reply_eval_cli 妈妈 --samples 20

    # 存下来，改完 prompt 再跑一次，两份对着看
    .venv/bin/python -m src.interfaces.cli.reply_eval_cli 妈妈 --out /tmp/eval-before.json

    # 花钱之前先数题面：每个聊天能出多少题、多少题是空心的（不认人、不调模型）
    .venv/bin/python -m src.interfaces.cli.reply_eval_cli --survey

**只读本地库，不联网、不碰 wechat-cli** —— 样本和答案都是已经存下来的历史。
所以先跑一次同步（`src.main` 或 `reply_cli` 都会顺手同步），这里才有新东西可测。

`--survey` 是**免费的那一步**：数出来"谁有多少道题、多少道题面是空的（对方只发了
语音/图片）"，才知道值不值得花钱跑基线、该先看哪几个聊天。
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from src.application.use_cases.contact_query import SESSION_SCAN
from src.application.use_cases.reply_eval import DEFAULT_HISTORY, DEFAULT_SAMPLES, DEFAULT_SEED
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.application.use_cases.run_record import EVAL_RUN_KIND, finish_run, start_run
from src.infrastructure.config import DEFAULT_DB_PATH
from src.interfaces.cli.common import need_llm
from src.interfaces.stacks.reply import ReplyEvalStack, build_reply_eval
from src.interfaces.views.reply_eval_report import render_eval_json, render_eval_report
from src.interfaces.views.reply_survey import (
    DEFAULT_ROWS as SURVEY_ROWS,
    render_survey_json,
    render_survey_report,
)
from src.interfaces.views.usage import render_usage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="评测：把历史里「我真实回的」藏起来，看他猜不猜得中"
    )
    parser.add_argument("name", nargs="?", default="",
                        help="联系人称呼，如 妈妈 / 老王（--survey 时不用给）")
    parser.add_argument("--survey", action="store_true",
                        help="普查题面：每个聊天能出多少题、多少题面是空的（不认人、不调模型、不花钱）")
    parser.add_argument("--sessions", type=int, default=SESSION_SCAN, metavar="N",
                        help=f"普查最多扫多少个聊天（默认 {SESSION_SCAN}），多的只扫最近聊过的")
    parser.add_argument("--rows", type=int, default=SURVEY_ROWS, metavar="N",
                        help=f"普查报告里列几个聊天（默认 {SURVEY_ROWS}）")
    parser.add_argument("--samples", type=int, default=DEFAULT_SAMPLES,
                        help=f"抽多少条样本（默认 {DEFAULT_SAMPLES}，0 表示全都要）")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT,
                        help=f"每题给几条候选（默认 {DEFAULT_COUNT}）")
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT,
                        help=f"带多少条最近对话当上下文（默认 {DEFAULT_CONTEXT}）")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help=f"抽样随机种子（默认 {DEFAULT_SEED}）—— 同一个种子抽的题一样，才能比前后两版")
    parser.add_argument("--history", type=int, default=DEFAULT_HISTORY, metavar="N",
                        help=f"从最近 N 条消息里挖样本（默认 {DEFAULT_HISTORY}）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只抽题、不调模型（先看题目抽得对不对）")
    parser.add_argument("--out", default=None, help="把结果写成 json 存下来（便于跟下一版对比）")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # 两件事只干一件。不给也不说是**用错**了，不是"那就跑个默认的" ——
    # 默认跑谁的评测？没有这么个人的话，跑出来的是错的东西。
    if not args.survey and not args.name:
        print(
            "[!] 要么给一个称呼（跑他的评测），要么加 --survey（只数题面、不花钱）",
            file=sys.stderr,
        )
        return 1

    with build_reply_eval(
        args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
        history=args.history,
    ) as stack:
        if args.survey:
            # 普查不认人、不调模型：有没有 key 都跑得起来（它就是那个免费的第一步）
            return _run_survey(stack, args)
        # dry run 一条模型都不调，没配 key 也让它跑 —— 那份题面本身就值得看
        if not args.dry_run and not need_llm(stack.config):
            return 2

        # 先落一行"开始了"，跑完再补结尾 —— 一轮评测要跑好几分钟（20 道题 = 40 次
        # 调用），中途 Ctrl-C 也得在流水里留下一行"没跑完"，而不是一片空白。
        t0 = datetime.now()
        run_id = start_run(stack.reply.run_log, EVAL_RUN_KIND, at=t0)
        try:
            report = stack.eval.run(
                args.name,
                samples=args.samples,
                count=args.count,
                seed=args.seed,
                context=args.context,
                progress=print,
                dry_run=args.dry_run,
            )
        except BaseException as exc:
            finish_run(stack.reply.run_log, run_id, EVAL_RUN_KIND, at=datetime.now(),
                       error=f"{type(exc).__name__}：{exc}")
            raise
        report = replace(report, usage=_usage_lines(stack, dry_run=args.dry_run))
        finish_run(stack.reply.run_log, run_id, EVAL_RUN_KIND, at=datetime.now(),
                   detail=report.to_detail())
        print()
        print(render_eval_report(report))

        if args.out:
            Path(args.out).write_text(render_eval_json(report) + "\n", encoding="utf-8")
            print(f"\n[存好了] {args.out}")

        if report.blocked:
            return 1
        if not report.samples:
            print("[!] 一条样本都没抽到（历史太短？先同步一次再来）", file=sys.stderr)
            return 1
        return 0


def _run_survey(stack: ReplyEvalStack, args) -> int:
    """数一遍题面。**一条模型都不调**，所以这里连 key 都不问。"""
    report = stack.eval.survey(
        limit=args.sessions if args.sessions > 0 else SESSION_SCAN,
        # 进度走 stderr：报告是要人看的，重定向到文件时别把进度条混进去
        progress=lambda index, total, name: print(
            f"[普查] {index}/{total} {name}", file=sys.stderr
        ),
    )
    print()
    print(render_survey_report(report, show_rows=max(args.rows, 1)))
    if args.out:
        Path(args.out).write_text(render_survey_json(report) + "\n", encoding="utf-8")
        print(f"\n[存好了] {args.out}")
    if not report.rows:
        print("[!] 本地一个聊天的消息都没有（先同步一次）", file=sys.stderr)
        return 1
    if report.runnable == 0:
        # 有题、但一道都跑不通（全是群聊）。**退非零**：脚本里它跟"跑成了"得分开 ——
        # 不然照着 0 道题去跑基线，白花一次钱。
        print("[!] 能真跑的一道题都没有（群聊的题回复链挡着，跑不了）", file=sys.stderr)
        return 1
    return 0


def _usage_lines(stack: ReplyEvalStack, *, dry_run: bool) -> str:
    """评测自己花的钱要单独说 —— 它是成本，不是收益。

    写候选和裁判分开记：换模型时第一件事就是看这两笔各占多少。
    """
    if dry_run:
        return ""
    lines = []
    writing = render_usage((stack.reply.client,))
    judging = render_usage((stack.judge_client,))
    if writing:
        lines.append(f"{writing}　（写候选）")
    if judging:
        lines.append(f"{judging}　（裁判）")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
