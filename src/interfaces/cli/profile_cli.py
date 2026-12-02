# src/interfaces/cli/profile_cli.py
"""命令行入口：看画像、刷画像。

在项目根目录执行（用项目自带的解释器）::

    # 先刷一个联系人（默认会先增量拉一次消息，再分析新片段）
    .venv/bin/python -m src.interfaces.cli.profile_cli refresh 妈妈

    # 历史太多、想分几轮慢慢回填（每轮最多 30 个片段，欠账会写在末尾）
    .venv/bin/python -m src.interfaces.cli.profile_cli refresh 妈妈 --episodes 50
    .venv/bin/python -m src.interfaces.cli.profile_cli refresh 妈妈 --all

    .venv/bin/python -m src.interfaces.cli.profile_cli show 妈妈      # 只看已有的画像
    .venv/bin/python -m src.interfaces.cli.profile_cli list           # 已建画像的联系人
    .venv/bin/python -m src.interfaces.cli.profile_cli who 妈          # 名字匹配到谁（不调模型）
    .venv/bin/python -m src.interfaces.cli.profile_cli pending 妈妈    # 对方还在等我什么
    .venv/bin/python -m src.interfaces.cli.profile_cli refresh-user    # 我自己的画像

`refresh` **只刷你点名的那几个人**：拉消息、抽事实、当场重渲这张关系卡（手动点名
就是"你要现在看"）。**「我的画像」不在它的副作用里**：要立刻重渲它，用 `refresh-user`；
定时那一轮则由周一 04:00 的 `rag_cli weekly --apply` 一起写（2026-11-02 起重构）。

每一轮（`refresh` / `refresh-user`）都会在 `job_run` 里留一行 —— 命令行上打完就滚没了，
而"那天刷了谁、欠多少片段、哪一版画像"是回头要问的。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta

from src.application.dtos.profile_result import (
    ContactRefreshResult,
    ProfileRefreshResult,
)
from src.application.ports.llm_client import LlmError
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.contact_query import ContactQueryUseCase, SessionMatch
from src.application.use_cases.profile_refresh import (
    DEFAULT_MAX_EPISODES,
    DEFAULT_RESYNC_DAYS,
)
from src.application.use_cases.run_record import PROFILE_RUN_KIND, finish_run, start_run
from src.domain.entities.chat_message import SenderRole
from src.infrastructure.config import DEFAULT_DB_PATH
from src.interfaces.cli.common import need_llm
from src.interfaces.stacks.profile import (
    ProfileStack,
    build_profile_stack,
)
from src.interfaces.views.profile_card import (
    render_contact_profile,
    render_profile_list,
    render_user_profile,
)
from src.interfaces.views.usage import render_usage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="联系人画像 / 用户画像")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    sub = parser.add_subparsers(dest="command", required=True)

    refresh = sub.add_parser("refresh", help="刷新联系人的画像")
    refresh.add_argument("names", nargs="+", help="联系人称呼，如 妈妈 / 老王")
    refresh.add_argument("--episodes", type=int, default=DEFAULT_MAX_EPISODES,
                         help=f"本轮最多分析几个片段（默认 {DEFAULT_MAX_EPISODES}）")
    refresh.add_argument("--all", action="store_true", help="不限额度，一次分析完（会花很多次调用）")
    refresh.add_argument("--force", action="store_true", help="对选中的片段重抽事实（先删旧事实）")
    refresh.add_argument("--no-sync", action="store_true", help="不先拉新消息，只用本地已有记录")
    refresh.add_argument("--resync-days", type=int, default=DEFAULT_RESYNC_DAYS, metavar="N",
                         help="刷新前按时间重拉最近 N 天（默认 "
                              f"{DEFAULT_RESYNC_DAYS}，0 表示只增量拉新消息）")

    show = sub.add_parser("show", help="打印已有的画像（不调模型）")
    show.add_argument("names", nargs="+", help="联系人称呼")
    show.add_argument("--version", type=int, default=0, help="看某个历史版本（调试用）")

    who = sub.add_parser("who", help="看名字匹配到哪个会话（不调模型）")
    who.add_argument("name")

    pending = sub.add_parser("pending", help="看对方还在等我回什么（不调模型）")
    pending.add_argument("name")
    pending.add_argument("--context", type=int, default=15, help="顺带打印最近多少条对话")

    sub.add_parser("list", help="列出已建画像的联系人")
    sub.add_parser("refresh-user", help="刷新我自己的画像")
    sub.add_parser("show-user", help="打印我的画像")
    return parser


# ---------------------------------------------------------------- 小工具

def _resolve(stack: ProfileStack, name: str) -> SessionMatch | None:
    """名字 -> 命中的会话（连同 ID 和显示名）。有歧义就列出来让用户自己选。"""
    resolution = stack.query.lookup(name)
    match = resolution.match
    if match is not None:
        tag = "（群聊）" if match.session.is_group else ""
        print(f"[匹配] {name} -> {match.session.display_name}{tag}"
              f"  ({match.reason}, {match.session.session_id})")
        return match

    candidates = resolution.candidates
    if not candidates:
        print(f"[!] 找不到「{name}」。先同步会话，或用 list 看看库里有哪些人", file=sys.stderr)
        return None
    print(f"[!]「{name}」匹配到多个会话，用更完整的名字再试：", file=sys.stderr)
    for item in candidates:
        print(f"      {item.session.display_name}  ({item.reason})", file=sys.stderr)
    return None


def _print_run_report(result) -> None:
    print(
        f"\n[本轮] 分析片段 {result.episodes_analyzed} 个（失败 {result.episodes_failed}），"
        f"新增事实 {result.facts_saved} 条，累计 {result.facts_total} 条，"
        f"画像版本 v{result.profile_version}"
    )
    if result.episodes_remaining:
        print(f"[欠账] 还有 {result.episodes_remaining} 个片段没分析"
              f"（共 {result.episodes_total} 个），再跑一次继续回填")
    for warning in result.warnings:
        print(f"[提醒] {warning}")


def run_detail(
    command: str,
    results: Sequence[ContactRefreshResult] = (),
    user_version: int = 0,
    *,
    warnings: Sequence[str] = (),
) -> dict[str, object]:
    """这一轮的报告，原样存进 `job_run.detail_json`。

    **字段名就是 DTO 的字段名**（跟 daily 的 `run_detail` 同一条规矩）：命令行打印的、
    库里存的、以后页面上看到的，得是同一个词。总数不在这儿另算一遍 —— 交给
    `ProfileRefreshResult` 自己的那几个 property，省得两处算法慢慢岔开。
    """
    total = ProfileRefreshResult(results=tuple(results))
    return {
        "command": command,          # refresh / refresh-user（同一个入口的两条命令）
        "contacts_refreshed": total.contacts_refreshed,
        "episodes_analyzed": total.episodes_analyzed,
        "episodes_failed": total.episodes_failed,
        "facts_saved": total.facts_saved,
        "facts_forgotten": total.facts_forgotten,
        "profiles_rendered": total.profiles_rendered,
        "backlog": total.backlog,
        "user_profile_version": user_version,
        "contacts": [_contact_row(item) for item in results],
        "warnings": list(warnings) + list(total.warnings),
    }


def _contact_row(result: ContactRefreshResult) -> dict[str, object]:
    """一个联系人那行。

    **不带 `profile` 那坨实体**：流水记的是"这一轮干了什么"，画像本身在别处
    （`/contact/<id>`）。整张卡塞进来的话，这一行会比别人重几十倍，翻流水还得先跳过它。
    """
    return {
        "session_id": result.session_id,
        "display_name": result.display_name,
        "is_group": result.is_group,
        "episodes_total": result.episodes_total,
        "episodes_analyzed": result.episodes_analyzed,
        "episodes_failed": result.episodes_failed,
        "episodes_remaining": result.episodes_remaining,
        "messages_total": result.messages_total,
        "messages_analyzed": result.messages_analyzed,
        "facts_saved": result.facts_saved,
        "facts_forgotten": result.facts_forgotten,
        "facts_total": result.facts_total,
        "profile_rendered": result.profile_rendered,
        "profile_version": result.profile_version,
        "skipped_reason": result.skipped_reason,
        "warnings": list(result.warnings),
    }


# ---------------------------------------------------------------- 子命令

def _cmd_refresh(stack: ProfileStack, args) -> int:
    if not need_llm(stack.config):
        return 2
    max_episodes = 0 if args.all else args.episodes

    # 这一轮也记一行流水（`job_run`，跟 daily 一个格式）。命令行上打完就滚没了，
    # 而"那天刷了谁、欠多少片段、哪一版画像"是回头要问的。
    run_id = start_run(stack.run_log, PROFILE_RUN_KIND, at=datetime.now())
    results: list[ContactRefreshResult] = []
    error = ""
    try:
        for name in args.names:
            match = _resolve(stack, name)
            if match is None:
                continue
            session = match.session
            session_id = session.session_id
            if not args.no_sync:
                try:
                    # ① 增量：水位线之后的新消息。
                    synced = stack.sync.sync_session(session)
                    fetched, saved = synced.fetched, synced.saved
                    # ② 再按时间重拉最近这几天。纯增量以水位线为界，**永远读不到**
                    # "变充实了的老消息" —— 微信的语音转写是后到的（你得点开那个
                    # 聊天它才转），补上转写的都是几天前的老消息，那些语音就会
                    # 永远是"看不见的内容"。按时间查是这个项目里唯一的捞法：
                    # 按"最近 N 条"数不行，N 条够几天完全取决于聊得多密。
                    window = ""
                    if args.resync_days > 0:
                        again = stack.sync.sync_session(
                            session,
                            since=datetime.now() - timedelta(days=args.resync_days),
                        )
                        fetched += again.fetched
                        saved += again.saved
                        window = f" + 最近 {args.resync_days} 天"
                    print(f"[同步] 拉取 {fetched} 条，新增 {saved} 条（增量{window}）")
                except WeChatGatewayError as e:
                    print(f"[!] 拉新消息失败，用本地已有记录继续：{e}", file=sys.stderr)
            try:
                result = stack.refresh.refresh_contact(
                    session_id, max_episodes=max_episodes, force=args.force
                )
            except LlmError as e:
                # 失败也要落到那一行上（`error` 那一栏）：不然它看着跟跑完没事一样
                error = f"刷新「{name}」失败：{e}"
                print(f"[!] {error}", file=sys.stderr)
                return 2
            results.append(result)
            _print_run_report(result)
            if result.profile is not None:
                print()
                print(render_contact_profile(result.profile))
            print()

        # 我自己的画像**不在这里顺手渲**（2026-11-02 起重构）：它一周一次，
        # 跟关系卡一起由 `rag_cli weekly --apply` 写（满 30 天才重渲一版）。
        # 手动要立刻重渲，用 `refresh-user` —— 那是一条显式的命令，不是副作用。
        return 0
    except BaseException as exc:
        # 炸在哪也要留在那一行里（跟 daily 一个道理），然后再抛
        error = f"{type(exc).__name__}：{exc}"
        raise
    finally:
        finish_run(stack.run_log, run_id, PROFILE_RUN_KIND, at=datetime.now(),
                   error=error, detail=run_detail("refresh", results))


def _cmd_show(stack: ProfileStack, args) -> int:
    for name in args.names:
        match = _resolve(stack, name)
        if match is None:
            continue
        session_id = match.session.session_id
        profile = (
            stack.profiles.get_contact_profile_version(session_id, args.version)
            if args.version
            else stack.profiles.get_contact_profile(session_id)
        )
        if profile is None:
            print(f"[!] {name} 还没有画像，先跑 refresh", file=sys.stderr)
            continue
        print(render_contact_profile(profile))
        print()
    return 0


def _cmd_who(stack: ProfileStack, args) -> int:
    candidates = ContactQueryUseCase(
        messages=stack.messages, profiles=stack.profiles
    ).match(args.name, limit=10)
    if not candidates:
        print(f"没有匹配「{args.name}」的会话")
        return 1
    for item in candidates:
        tag = "[群]" if item.session.is_group else ""
        unread = f" {item.session.unread_count} 未读" if item.session.unread_count else ""
        print(f"  {item.score:.1f}  {item.session.display_name}{tag}"
              f"  最后消息 {item.session.last_message_time:%Y-%m-%d %H:%M}{unread}"
              f"   ({item.reason})")
    return 0


def _cmd_pending(stack: ProfileStack, args) -> int:
    match = _resolve(stack, args.name)
    if match is None:
        return 1
    pending = stack.query.pending_reply(match.session, context=args.context)
    if pending is None:
        print("[!] 本地没有这个会话", file=sys.stderr)
        return 1

    if pending.local_only_reason:
        # 群聊就算有人在等，也不会走"问 agent"这条路，先说清楚免得白等
        print(f"\n[不会推给 agent] {pending.local_only_reason}")

    print(f"\n我最后一条：{_line(pending.my_last)}")
    if not pending.needs_reply:
        print("对方没有在等我回话（最后说话的是我）")
    else:
        print(f"对方等回复 {len(pending.waiting)} 条：")
        for message in pending.waiting:
            print("  " + _line(message))
    if pending.context:
        print(f"\n最近 {len(pending.context)} 条：")
        for message in pending.context:
            print("  " + _line(message))
    return 0


def _line(message) -> str:
    if message is None:
        return "（无）"
    who = "我" if message.sender_role is SenderRole.USER else (message.sender_name or "对方")
    return f"[{message.timestamp:%m-%d %H:%M}] {who}: {message.content[:70]}"


def _cmd_list(stack: ProfileStack, args) -> int:
    print(render_profile_list(stack.profiles.list_contact_profiles(limit=50)))
    return 0


def _cmd_refresh_user(stack: ProfileStack, args) -> int:
    if not need_llm(stack.config):
        return 2
    # 跟 `refresh` 一样留一行流水：它跟 `refresh` 是同一件事的两半，分开记才答得上
    # "我的画像是哪次刷的"
    run_id = start_run(stack.run_log, PROFILE_RUN_KIND, at=datetime.now())
    detail: dict[str, object] = {"command": "refresh-user"}
    error = ""
    try:
        result = stack.refresh.refresh_user()
        detail = run_detail("refresh-user", user_version=result.profile_version,
                            warnings=result.warnings)
        print(f"[本轮] 覆盖 {result.contacts_analyzed} 个联系人 / {result.facts_used} 条事实 / "
              f"{result.style_messages} 条我发的消息，版本 v{result.profile_version}")
        for warning in result.warnings:
            print(f"[提醒] {warning}")
        if result.profile is not None:
            print()
            print(render_user_profile(result.profile))
        return 0
    except BaseException as exc:
        error = f"{type(exc).__name__}：{exc}"
        raise
    finally:
        finish_run(stack.run_log, run_id, PROFILE_RUN_KIND, at=datetime.now(),
                   error=error, detail=detail)


def _cmd_show_user(stack: ProfileStack, args) -> int:
    profile = stack.profiles.get_user_profile()
    if profile is None:
        print("还没有用户画像，先跑 refresh-user", file=sys.stderr)
        return 1
    print(render_user_profile(profile))
    return 0


_COMMANDS = {
    "refresh": _cmd_refresh,
    "show": _cmd_show,
    "who": _cmd_who,
    "pending": _cmd_pending,
    "list": _cmd_list,
    "refresh-user": _cmd_refresh_user,
    "show-user": _cmd_show_user,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with build_profile_stack(
        args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
    ) as stack:
        code = _COMMANDS[args.command](stack, args)
        usage = render_usage(stack.clients)
        if usage:
            print(f"\n{usage}")
        return code


if __name__ == "__main__":
    raise SystemExit(main())
