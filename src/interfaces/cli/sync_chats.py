# src/interfaces/cli/sync_chats.py
"""命令行入口：把微信会话与消息从 wechat-cli 同步到本地库。

在项目根目录执行::

    python -m src.interfaces.cli.sync_chats                  # 最近 50 个会话，增量一次拉完
    python -m src.interfaces.cli.sync_chats --sessions 50 --messages 500
    python -m src.interfaces.cli.sync_chats --only-unread     # 只同步有未读的会话
    python -m src.interfaces.cli.sync_chats --full            # 忽略水位线，重新拉一页
    python -m src.interfaces.cli.sync_chats --account 小号     # 指定微信账号
    python -m src.interfaces.cli.sync_chats --show 10         # 同步后打印本地会话与最近消息
    python -m src.interfaces.cli.sync_chats --prune           # 顺手清掉库里已存的非真人会话
    python -m src.interfaces.cli.sync_chats --backfill --dry-run    # 看看该往过去补多少
    python -m src.interfaces.cli.sync_chats --backfill             # 真补

`--messages` 是**一次要多少条**，不是页大小 —— 一次请求要够，不翻页。跟 wechat-cli
本身无关（它的 `--offset` 翻页是干净的）：我们的 message_id 对"同一分钟、同一人、
同样正文"的重复消息用"本次请求里的第几次出现"编号，`--offset` 把这种组从中间切开时，
两页会编出同一个 id，去重时被吞掉（实测 200 条一页少 37、500 少 16、2000 少 2、
一次要 2 万一条不少）。默认 2 万比任何人的历史都长，等于"有多少要多少"。
详见 message_sync 的模块文档。

`--backfill` 是另一条路：往**过去**补。首次同步把水位线钉在最新一条上之后，更早的
记录只有这条路能拿。补多深由热度决定（热的人补几千条，冷的人几百条），
依据在 `domain/services/sync_depth.py`。

公众号（`gh_` 开头）、文件传输助手这类会话**不同步也不落库** —— 判定规则在
`domain/services/session_scope.py`。老库里已经存下的用 `--prune` 清一次。
"""

from __future__ import annotations

import argparse
import sys

from src.application.dtos.sync_result import SyncResult
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.message_sync import (
    DEFAULT_MESSAGE_LIMIT,
    DEFAULT_SESSION_LIMIT,
)
from src.domain.services.sync_depth import DEFAULT_DEPTH_WEEKS
from src.infrastructure.config import DEFAULT_DB_PATH, load_config
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.interfaces.stacks.sync import (
    BackfillReport,
    build_message_sync,
    run_backfill_job,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从 wechat-cli 同步会话与消息到本地")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号（默认账号可不填）")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    parser.add_argument("--sessions", type=int, default=DEFAULT_SESSION_LIMIT, help="同步多少个会话")
    parser.add_argument("--messages", type=int, default=DEFAULT_MESSAGE_LIMIT,
                        help="一次要多少条（不翻页；要多少给多少就会告警）")
    parser.add_argument("--only-unread", action="store_true", help="只同步有未读的会话")
    parser.add_argument("--full", action="store_true", help="忽略水位线，重新要最新的一批")
    parser.add_argument("--show", type=int, default=0, metavar="N", help="同步后打印前 N 个会话及其最近消息")
    parser.add_argument("--prune", action="store_true",
                        help="顺手删掉库里已存的非联系人会话（公众号、文件传输助手…）")
    parser.add_argument("--backfill", action="store_true",
                        help="往过去补：按热度决定每个会话该在本地留多深")
    parser.add_argument("--backfill-weeks", type=int, default=DEFAULT_DEPTH_WEEKS, metavar="N",
                        help=f"按最近 N 周的量算该补多深（默认 {DEFAULT_DEPTH_WEEKS}）")
    parser.add_argument("--dry-run", action="store_true",
                        help="配合 --backfill：只打印计划，一条都不拉")
    return parser


def _print_report(result: SyncResult) -> None:
    print(f"会话 {result.sessions_synced} 个，拉取 {result.messages_fetched} 条，新入库 {result.messages_saved} 条")
    for item in result.sessions:
        tag = " [群]" if item.is_group else ""
        if item.skipped:
            print(f"  - {item.display_name}{tag}  没拉（{item.skipped_reason}）")
            continue
        if item.is_backfill:
            print(f"  - {item.display_name}{tag}  拉取 {item.fetched} / 新增 {item.saved}"
                  f"  本地 {item.local_total} / 目标 {item.backfill_target}")
            continue
        since = f" since {item.since:%Y-%m-%d %H:%M}" if item.since else " (全量窗口)"
        tail = f"  本地共 {item.local_total} 条" if item.local_total else ""
        print(f"  - {item.display_name}{tag}  拉取 {item.fetched} / 新增 {item.saved}{since}{tail}")
    warnings = result.warnings
    if warnings:
        print(f"[!] {len(warnings)} 条告警：", file=sys.stderr)
        for warning in warnings[:10]:
            print(f"    {warning}", file=sys.stderr)
    # 挡掉的要说出来，不然用户会以为"我明明有这个人"。
    if result.skipped:
        print(f"[屏蔽] {len(result.skipped)} 个非真人会话，不拉：")
        for name, reason in result.skipped:
            print(f"  - {name}  （{reason}）")


def _print_backfill(report: BackfillReport, *, dry_run: bool) -> None:
    head = "回填计划（没拉任何东西）" if dry_run else "回填结果"
    print(f"\n{head}：{len(report.plans)} 个会话，其中 {len(report.needed)} 个需要补")
    if not report.needed:
        print("  本地都够深了，不用补")
    for plan in report.needed:
        target = plan.target
        suffix = "  [触顶]" if target.hit_ceiling else ""
        print(f"  - {plan.display_name}  本地 {plan.local_before} → 目标 {target.messages}"
              f"（差 {plan.shortfall}）{suffix}")
        print(f"      {target.reason}")

    if dry_run:
        return
    print()
    _print_report(report.result)
    short = [s for s in report.result.sessions if s.backfill_shortfall]
    for item in short:
        why = "已经挖到历史尽头了" if item.exhausted else "这轮页数用完了，下次接着补"
        print(f"  [!] {item.display_name} 还差 {item.backfill_shortfall} 条没补到 —— {why}")


def _print_local(repo: SqliteMessageRepository, limit: int) -> None:
    print(f"\n本地库 {repo.db_path}（共 {repo.count_messages()} 条消息）")
    for session in repo.list_sessions(limit=limit):
        tag = " [群]" if session.is_group else ""
        unread = f" ({session.unread_count} 未读)" if session.unread_count else ""
        when = session.last_message_time.strftime("%Y-%m-%d %H:%M")
        total = repo.count_messages(session.session_id)
        print(f"  [{when}] {session.display_name}{tag}{unread}  本地 {total} 条")
        # list_messages 按时间正序返回，想看最新几条得从尾部取
        for message in repo.list_messages(session.session_id, limit=3, offset=max(0, total - 3)):
            print(f"      {message.timestamp:%m-%d %H:%M} <{message.sender_role.value}> "
                  f"{message.sender_name or '-'}: {message.content[:60]}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # `--db` 不给就用 config.toml 的 db_path（别的 CLI 是各栈自己读配置；
    # 这一条自己开仓储，所以在这里补一次）。
    if args.db is None:
        args.db = str(load_config(args.config).db_path)
    if args.backfill:
        return _run_backfill(args)
    with SqliteMessageRepository(args.db) as repo:
        use_case = build_message_sync(account=args.account, executable=args.executable, repo=repo)
        try:
            result = use_case.sync_messages(
                session_limit=args.sessions,
                messages_per_session=args.messages,
                only_unread=args.only_unread,
                full=args.full,
            )
        except WeChatGatewayError as e:
            print(f"[!] 调用 wechat-cli 失败：{e}", file=sys.stderr)
            return 2
        _print_report(result)
        if args.prune:
            removed = use_case.prune_non_contacts()
            if removed:
                print(f"\n[清理] 删掉库里 {len(removed)} 个非真人会话及其消息：")
                for name, reason in removed:
                    print(f"  - {name}  （{reason}）")
            else:
                print("\n[清理] 库里没有非真人会话")
        if args.show:
            _print_local(repo, args.show)
    return 0


def _run_backfill(args) -> int:
    """往过去补。自己开仓储，因为 run_backfill_job 内部要算热度、跑翻页。"""
    try:
        report = run_backfill_job(
            db_path=args.db,
            account=args.account,
            executable=args.executable,
            weeks=args.backfill_weeks,
            session_limit=args.sessions,
            dry_run=args.dry_run,
        )
    except WeChatGatewayError as e:
        print(f"[!] 调用 wechat-cli 失败：{e}", file=sys.stderr)
        return 2
    _print_backfill(report, dry_run=args.dry_run)
    if args.show:
        with SqliteMessageRepository(args.db) as repo:
            _print_local(repo, args.show)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
