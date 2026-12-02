# src/interfaces/cli/travel_cli.py
"""命令行入口：看某个联系人的旅游偏好，或者**排一次行程**。

在项目根目录执行（用项目自带的解释器）::

    # 先看捞到了什么材料 —— 不调模型、不花钱
    .venv/bin/python -m src.interfaces.cli.travel_cli brief --contact 小林 --evidence-only

    # 归纳成一份 brief（只读偏好，不排行程、不碰地图）
    .venv/bin/python -m src.interfaces.cli.travel_cli brief --contact 小林

    # 把你发给 bot 的那句话一起给它（约束往往在你这边：什么时候、几天、多少钱）
    .venv/bin/python -m src.interfaces.cli.travel_cli brief --contact 小林 \\
        --me "寒假想去个暖和地方，三四天，预算两千"

    # 排一次行程（**要地图**）。给 --amap 走高德真数据，或 --fake-map 用离线假地图
    .venv/bin/python -m src.interfaces.cli.travel_cli plan --contact 小林 \\
        --me "寒假去杭州，三天，预算两千" --days 3 --amap

`--evidence-only` 是**先看捞得对不对**那一步：只查库、不调模型，所以没配模型 key 也能跑。
真要出结论才需要 key，没配就退 2（跟 `reply_cli` 一个口径）。

`plan` 那条**必须显式选一条地图**：`--amap`（要 config.toml 的 `[amap] key`，
走真数据）或者 `--fake-map`（离线假地图）。两个都不给就是**明确报错退 2**，
不会偷偷用假的排一份出来 —— 假地图排出来的行程看着像真的，
这一点必须由人自己说"我知道这是假的"。

每一轮都在 `job_run` 里留一行（`kind=travel`）：问的是谁、材料多少条、模型给了什么、
地图查了几次、校验挑出了什么。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from src.application.use_cases.run_record import TRAVEL_RUN_KIND, finish_run, start_run
from src.application.use_cases.travel_preference import DEFAULT_DAYS
from src.infrastructure.config import DEFAULT_DB_PATH, missing_amap_hint
from src.interfaces.cli.common import need_llm
from src.interfaces.stacks.travel import TravelStack, build_travel_stack
from src.interfaces.views.progress import StderrProgressSink
from src.interfaces.views.travel_brief import render_travel_brief, render_travel_evidence
from src.interfaces.views.travel_plan import render_travel_plan, render_travel_plan_chat
from src.interfaces.views.usage import render_usage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="联系人旅游偏好 / 行程（P4：排行程要地图）")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    sub = parser.add_subparsers(dest="command", required=True)

    brief = sub.add_parser("brief", help="攒材料并归纳成一份旅游 brief")
    brief.add_argument("--contact", required=True, help="联系人称呼，如 小林")
    brief.add_argument("--me", default="",
                       help="你发给 bot 的那句话（约束/诉求；它不在任何聊天记录里）")
    brief.add_argument("--days", type=int, default=DEFAULT_DAYS, metavar="N",
                       help=f"只看最近 N 天（默认 {DEFAULT_DAYS} = 不限）")
    brief.add_argument("--evidence-only", action="store_true",
                       help="只打材料，不调模型（不花钱，没 key 也能跑）")
    brief.add_argument("--json", action="store_true", help="打 json（给脚本用）")
    brief.add_argument("--no-evidence", action="store_true", help="不打下面那段材料清单")

    plan = sub.add_parser("plan", help="排一次行程（先说清去哪；带地图查真数据）")
    plan.add_argument("--contact", required=True, help="联系人称呼（排给谁玩）")
    plan.add_argument("--me", default="", help="你发给 bot 的那句话（天数、预算、什么时候）")
    plan.add_argument("--days", type=int, default=0, metavar="N",
                      help="排几天（默认 0 = 按材料里的说法定）")
    plan.add_argument("--origin", default="", help="从哪出发")
    plan.add_argument("--destination", default="",
                      help="去哪（不给就从 brief 里挑一个 TA 说想去的）")
    plan.add_argument("--amap", action="store_true",
                      help="用**高德地图**（要 config.toml 里 [amap] key；真数据）")
    plan.add_argument("--fake-map", action="store_true",
                      help="用**离线假地图**（地名/距离/营业时间都是编的，只为跑通链路）")
    plan.add_argument("--evidence", action="store_true", help="连偏好材料一起打出来")
    plan.add_argument("--chat-id", default="",
                      help="按哪个会话记这一趟（给了就能下一次接着改，比如 cli:小林）")
    plan.add_argument("--json", action="store_true", help="打 json（给脚本用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    wants_map = args.command == "plan"
    with build_travel_stack(
        args.db,
        config_path=args.config,
        fake_map=bool(getattr(args, "fake_map", False)),
        amap=bool(getattr(args, "amap", False)),
    ) as stack:
        # `--evidence-only` 只查库、不调模型 —— 没配 key 也该能跑（跟原来一样）
        if not getattr(args, "evidence_only", False) and not need_llm(stack.config):
            return 2
        if wants_map:
            return _run_plan(stack, args)
        return _run_brief(stack, args)


def _run_brief(stack: TravelStack, args: argparse.Namespace) -> int:
    run_id = start_run(stack.run_log, TRAVEL_RUN_KIND, at=datetime.now())
    error = ""
    detail: dict[str, object] | None = None
    try:
        if args.evidence_only:
            evidence = stack.travel.gather(args.contact, request=args.me, days=args.days)
            detail = evidence.to_detail()
            if args.json:
                print(json.dumps(detail, ensure_ascii=False, indent=2, default=str))
            else:
                print(render_travel_evidence(evidence))
            if evidence.candidates:
                print(f"[!]「{args.contact}」匹配到多个会话，用更完整的名字再试：",
                      file=sys.stderr)
                for item in stack.travel.candidates(args.contact):
                    print(f"      {item.session.display_name}  ({item.reason})",
                          file=sys.stderr)
                return 1
            if evidence.blocked:
                print(f"[!] {evidence.blocked_reason}", file=sys.stderr)
                return 1
            return 0

        brief = stack.travel.brief(args.contact, request=args.me, days=args.days)
        detail = brief.to_detail()
        if args.json:
            print(json.dumps(detail, ensure_ascii=False, indent=2, default=str))
        else:
            print(render_travel_brief(brief, show_evidence=not args.no_evidence))
            usage = render_usage((stack.client,))
            if usage:
                print(f"\n{usage}")

        if brief.evidence.needs_clarification:
            print(f"[!]「{args.contact}」匹配到多个会话，用更完整的名字再试：",
                  file=sys.stderr)
            for item in stack.travel.candidates(args.contact):
                print(f"      {item.session.display_name}  ({item.reason})",
                      file=sys.stderr)
            return 1
        if brief.evidence.blocked:
            print(f"[!] {brief.evidence.blocked_reason}", file=sys.stderr)
            return 1
        if not brief.ok:
            if brief.failed:
                # 模型没读成（超时 / 返回不合法）—— 这才是这一轮没给成。
                # 原因已经在 warnings 里打出来了。
                error = "；".join(brief.warnings) or "模型没读成"
                return 1
            # 读了材料、明说"这里头没有依据" —— **有意的结果，不是失败**
            # （跟 `reply_cli` 那边"只说明了原因"一个口径）。
            return 0
        return 0
    except BaseException as exc:
        error = f"{type(exc).__name__}：{exc}"
        raise
    finally:
        finish_run(stack.run_log, run_id, TRAVEL_RUN_KIND, at=datetime.now(),
                   error=error, detail=detail)


def _run_plan(stack: TravelStack, args: argparse.Namespace) -> int:
    """排一次行程。**没地图就明说、退 2** —— 不退回 brief，也不假装排过。"""
    if stack.plan is None:
        if getattr(args, "amap", False):
            print(missing_amap_hint(), file=sys.stderr)
        else:
            print(
                "这条链要地图，选一条：\n"
                "  --amap       走高德（要 config.toml 里 [amap] key）\n"
                "  --fake-map   用离线假地图（不花钱，但地名/时间都是编的）",
                file=sys.stderr,
            )
        return 2

    run_id = start_run(stack.run_log, TRAVEL_RUN_KIND, at=datetime.now())
    error = ""
    result = None
    detail: dict[str, object] | None = None
    chat_id = str(getattr(args, "chat_id", "") or "")
    trip = None
    block = ""
    try:
        if chat_id and stack.memory is not None and stack.memory.is_cancel(args.me):
            # 跟企微入口一个规矩：「算了」清掉这一趟，不花一次排行程的钱
            stack.memory.forget(chat_id)
            detail = {"trip": {"cancelled": True}}
            print("好，这趟先放下。想重新弄的时候再说一遍就行。")
            return 0
        if chat_id and stack.memory is not None:
            # 跟企微 / OpenClaw 一个规矩：给了 `--chat-id` 就按这个会话记这一趟，
            # 下一次（同一个 id）说「三天」能接着改。
            trip = stack.memory.observe(
                chat_id, contact=args.contact, text=args.me or args.contact,
                now=datetime.now(),
            )
            block = stack.memory.block(trip.session) if trip is not None else ""
        result = stack.plan.plan(
            args.contact,
            session_id=None,
            request=args.me,
            context=block,
            budget_text=trip.session.slots.budget if trip is not None else "",
            days=args.days or (trip.session.slots.days if trip is not None else 0),
            # 命令行显式给的值优先；没给就用这一趟已定的（--chat-id 那条路）
            origin=args.origin or (trip.session.slots.origin if trip is not None else ""),
            destination=args.destination or (
                trip.session.slots.destination if trip is not None else ""
            ),
            now=datetime.now(),
            # 进度写 stderr（stdout 只留最终文字，管道才不会被污染）——
            # 一轮 30 秒起步，命令行上也不该对着空屏等
            progress=StderrProgressSink(),
        )
        detail = result.to_detail()
        if trip is not None:
            detail["trip"] = {
                "slots": trip.session.slots.summary(),
                "turns": len(trip.session.turns),
                "restarted": trip.restarted,
                "has_plan": bool(trip.session.plan_text),
            }
        if chat_id and stack.memory is not None and result.plan.ok:
            saved = stack.memory.remember(
                chat_id, contact=args.contact,
                plan_text=render_travel_plan_chat(result), now=datetime.now(),
            )
            if trip is not None and saved is not None:
                detail["trip"] = {
                    **(detail.get("trip") or {}),
                    "turns": len(saved.turns),
                    "has_plan": True,
                }
        if args.json:
            print(json.dumps(detail, ensure_ascii=False, indent=2, default=str))
        else:
            print(render_travel_plan(result, show_evidence=args.evidence))
            usage = render_usage((stack.client,))
            if usage:
                print(f"\n{usage}")
        if result.blocked_reason:
            print(f"[!] {result.blocked_reason}", file=sys.stderr)
            return 1
        if result.failed:
            error = "；".join(result.warnings) or "模型没排出行程"
            return 1
        return 0
    except BaseException as exc:
        error = f"{type(exc).__name__}：{exc}"
        raise
    finally:
        finish_run(
            stack.run_log, run_id, TRAVEL_RUN_KIND, at=datetime.now(),
            error=error, detail=detail,
        )
        # 顺手清掉过期的地图缓存（`map_cache` 只增不减的话，一年后就是一张脏表）
        if stack.map_cache is not None:
            stack.map_cache.purge()


if __name__ == "__main__":
    raise SystemExit(main())
