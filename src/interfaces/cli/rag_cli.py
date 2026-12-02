# src/interfaces/cli/rag_cli.py
"""RAG 生命周期的 demo 入口。

    # 谁该进、谁该缩（dry run，不动任何东西）
    .venv/bin/python -m src.interfaces.cli.rag_cli status
    .venv/bin/python -m src.interfaces.cli.rag_cli status 小林 --apply

    # 缩索引会缩成什么样 —— 三个候选并排比（用户还没选定策略）
    .venv/bin/python -m src.interfaces.cli.rag_cli shrink 小林

    # 真建一次索引，然后"如果对方这么说，我以前是怎么回的"
    .venv/bin/python -m src.interfaces.cli.rag_cli ask 小林 "你今天回来吃饭吗"

    # 每周一轮：同步新记录 + 算一遍热度 + 渲这一周的卡和我的画像
    # （默认 dry run，加 --apply 才推进状态 / 写卡）
    # 定时交给 launchd / crontab：每周一次，跟判据（连热四周）同一个尺度
    .venv/bin/python -m src.interfaces.cli.rag_cli weekly --apply

**细节记忆那两格**（跟上面那套是两码事，要嵌入 key）：

    # 把事实灌进向量库（默认灌所有有事实的人；先 --dry-run 看人数）
    .venv/bin/python -m src.interfaces.cli.rag_cli ingest --dry-run
    .venv/bin/python -m src.interfaces.cli.rag_cli ingest 阿文

    # 按一句话检索这个人的记忆（看捞出来什么 —— 只能靠眼睛判好不好用）
    .venv/bin/python -m src.interfaces.cli.rag_cli recall 阿文 "上次说的实习怎么样了"

上面那套（status / shrink / ask / weekly）**嵌入还是本地哈希占位**（不懂语义），
所以 `ask` 的相似度没有参考价值 —— 那套管的是"谁该进 RAG"的生命周期，
跟细节记忆各走各的。下面 ingest / recall 用的是真嵌入（阿里百炼）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.message_reader import read_tail
from src.application.use_cases.message_sync import DEFAULT_MESSAGE_LIMIT
from src.application.use_cases.reply_retrieval import DEFAULT_TOP_K
from src.application.use_cases.run_record import WEEKLY_RUN_KIND, finish_run, start_run
from src.domain.services.rag_shrink import CANDIDATES, compare
from src.infrastructure.config import DEFAULT_DB_PATH
from src.interfaces.stacks.memory_index import (
    MemoryNotConfigured,
    RagRegistryUnavailable,
    build_index_stack,
    sessions_in_rag,
    sessions_with_facts,
)
from src.interfaces.stacks.profile import (
    build_profile_stack,
    compose_recent,
    compose_user_profile,
)
from src.interfaces.stacks.rag import (
    build_rag_stack,
    run_weekly_round,
    weekly_exit_code,
    weekly_run_detail,
)
from src.interfaces.views.rag_report import (
    render_index_stats,
    render_memory_index,
    render_memory_recall,
    render_retrieval,
    render_shrink_comparison,
    render_status,
    render_weekly,
)

DEFAULT_ASK_MESSAGES = 2000


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RAG 生命周期 demo")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--registry", default=None, help="索引状态的落盘文件")
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="谁该进、谁该缩（默认 dry run）")
    status.add_argument("names", nargs="*", help="只看这几个联系人（默认全部）")
    status.add_argument("--weeks", type=int, default=8, help="展示最近多少周")
    status.add_argument("--months", type=int, default=12, help="展示最近多少个月（半年档要 6）")
    status.add_argument("--sessions", type=int, default=50, help="最多判定几个会话")
    status.add_argument("--apply", action="store_true", help="真的推进状态（默认只报告）")

    shrink = sub.add_parser("shrink", help="缩索引的候选策略并排比较（不选定）")
    shrink.add_argument("name", help="联系人称呼")
    shrink.add_argument("--weeks", type=int, default=40, help="拿最近多少周参与比较")

    ask = sub.add_parser("ask", help="建索引并检索「我以前是怎么回的」")
    ask.add_argument("name", help="联系人称呼")
    ask.add_argument("query", help="对方（可能）会说的话")
    ask.add_argument("--messages", type=int, default=DEFAULT_ASK_MESSAGES,
                     help=f"索引最近多少条消息（默认 {DEFAULT_ASK_MESSAGES}）")
    ask.add_argument("--k", type=int, default=DEFAULT_TOP_K, help="返回几条")
    ask.add_argument("--no-sync", action="store_true", help="不拉新消息，只用本地已有记录")

    weekly = sub.add_parser("weekly",
                            help="每周一轮：同步新记录 + 算热度 + 渲卡（默认 dry run）")
    weekly.add_argument("--sessions", type=int, default=50, help="最多管几个会话")
    weekly.add_argument("--messages", type=int, default=DEFAULT_MESSAGE_LIMIT,
                        help=f"每个会话一次要多少条（默认 {DEFAULT_MESSAGE_LIMIT}）")
    weekly.add_argument("--apply", action="store_true",
                        help="真的推进索引状态、写卡（默认只报告；同步照做 —— 那是这一轮的本职）")

    ingest = sub.add_parser("ingest", help="把事实灌进记忆向量库（要嵌入 key）")
    ingest.add_argument("names", nargs="*", help="只灌这几个人（默认：所有有事实的人）")
    ingest.add_argument("--dry-run", action="store_true",
                        help="只数一遍有多少人多少条，不嵌入也不写库")
    ingest.add_argument("--no-rebuild", action="store_true",
                        help="不先删这个人旧的索引（默认重建：删了重灌，幂等）")

    recall = sub.add_parser("recall", help="按一句话检索这个人的记忆（要嵌入 key）")
    recall.add_argument("name", help="联系人称呼")
    recall.add_argument("query", help="要回的那句话 / 想问的事")
    recall.add_argument("--k", type=int, default=DEFAULT_TOP_K, help="取几条（默认 20）")
    return parser


# ---------------------------------------------------------------- 小工具

def _resolve(stack, name: str):
    query = ContactQueryUseCase(messages=stack.messages, profiles=None)
    resolution = query.lookup(name)
    match = resolution.match
    if match is None:
        candidates = resolution.candidates
        if not candidates:
            print(f"[!] 库里找不到「{name}」，先跑 sync_chats", file=sys.stderr)
        else:
            print(f"[!]「{name}」匹配到多个，写全一点：", file=sys.stderr)
            for item in candidates:
                print(f"      {item.session.display_name}  ({item.reason})", file=sys.stderr)
        return None
    session = match.session
    print(f"[匹配] {name} -> {session.display_name}  ({session.session_id})")
    return session


# ---------------------------------------------------------------- 子命令

def _cmd_status(stack, args) -> int:
    result = stack.heat.status(
        names=args.names,
        session_limit=args.sessions,
        apply=args.apply,
    )
    print(render_status(result, spark_width=min(args.weeks, 40)))
    return 0


def _cmd_shrink(stack, args) -> int:
    session = _resolve(stack, args.name)
    if session is None:
        return 1
    result = stack.heat.status(names=[session.display_name], session_limit=200)
    if not result.rows:
        print("[!] 没拿到这个人的热度", file=sys.stderr)
        return 1
    snapshot = result.rows[0].snapshot
    plans = compare(snapshot.weekly, CANDIDATES)
    print()
    print(render_shrink_comparison(snapshot, plans))
    return 0


def _cmd_ask(stack, args) -> int:
    session = _resolve(stack, args.name)
    if session is None:
        return 1

    if not args.no_sync:
        try:
            synced = stack.sync.sync_session(session, limit=args.messages, full=True)
            print(f"[同步] 拉取 {synced.fetched} 条，新增 {synced.saved} 条")
        except WeChatGatewayError as error:
            print(f"[!] 拉新消息失败，用本地已有记录继续：{error}", file=sys.stderr)

    messages = read_tail(stack.messages, session.session_id, args.messages)
    if not messages:
        print("[!] 本地没有这个会话的消息", file=sys.stderr)
        return 1

    stats = stack.retrieval.build(session.session_id, messages)
    print(render_index_stats(stats))
    print()
    result = stack.retrieval.run(session.session_id, " ".join(args.query.split()), k=args.k,
                                 stats=stats)
    print(render_retrieval(result))
    return 0


def _cmd_weekly(stack, args) -> int:
    # 先落一行"开始了"：这一轮要翻几十个人的历史，launchd 那头只有日志。
    # 中途超时/断网时，job_run 里也能看出"跑过、炸在哪"，而不是一片空白。
    run_id = start_run(getattr(stack, "run_log", None), WEEKLY_RUN_KIND,
                       at=datetime.now())
    try:
        report = run_weekly_round(
            sync=stack.sync,
            heat=stack.heat,
            session_limit=args.sessions,
            messages_per_session=args.messages,
            apply=args.apply,
        )
    except BaseException as exc:
        finish_run(getattr(stack, "run_log", None), run_id, WEEKLY_RUN_KIND,
                   at=datetime.now(), error=f"{type(exc).__name__}：{exc}")
        raise

    print(render_weekly(report))
    # **weekly 的第二步和第三步：渲卡**（2026-11-02 起重构）。
    # daily 只抽事实、不写卡、也不渲我的画像；这两件事都在这里做：
    #   ① 这一周更新过事实的人 → 一人一张关系卡（`compose_recent`）
    #   ② 我的画像 → 满 30 天才重渲（`compose_user_profile`）
    # 只有 `--apply` 才花钱 —— dry run 一律不调模型。
    detail = weekly_run_detail(report)
    if args.apply:
        composed, user_version, user_rendered = _compose_this_week(args)
        detail["composed"] = sum(1 for item in composed if item.profile_rendered)
        detail["compose_unchanged"] = sum(1 for item in composed if not item.profile_rendered)
        detail["composed_names"] = [item.display_name for item in composed]
        detail["user_profile_version"] = user_version
        detail["user_composed"] = user_rendered
    else:
        print("[渲卡] dry run：关系卡和「我的画像」都不渲（加 --apply 才写）")
    finish_run(getattr(stack, "run_log", None), run_id, WEEKLY_RUN_KIND,
               at=datetime.now(), detail=detail)
    return weekly_exit_code(report)


def _compose_this_week(args) -> tuple[tuple, int, bool]:
    """渲关系卡 + 我的画像。单独开一套画像栈（它要模型客户端）。

    返回 `(关系卡结果, 我的画像版本, 这一轮有没有新写一版)`。

    渲卡失败**不改变退出码**：热度和登记处已经跑完了，卡晚一周还能补；
    但这句一定要打在日志里，不然"周一跑完卡没变"又要靠猜。
    """
    try:
        with build_profile_stack(
            args.db, account=args.account, executable=args.executable,
            config_path=args.config,
        ) as profile_stack:
            composed = compose_recent(profile_stack)
            user = compose_user_profile(profile_stack)
            if user is not None:
                return composed, user.profile_version, user.rendered
            # 没到 30 天：版本号照样要记进流水（"这周用的是哪一版"）
            stored = profile_stack.profiles.get_user_profile()
            return composed, (stored.version if stored is not None else 0), False
    except Exception as error:  # noqa: BLE001 —— 渲卡坏了不能把这一轮的结论带走
        print(f"[!] 渲卡那一步没跑成（热度和登记处照常）：{type(error).__name__}：{error}",
              file=sys.stderr)
        return (), 0, False


def _cmd_ingest(stack, args) -> int:
    if args.names:
        picked: list[tuple[str, str]] = []
        for name in args.names:
            session = _resolve(stack, name)
            if session is None:
                return 1
            picked.append((session.session_id, session.display_name))
    else:
        picked = sessions_with_facts(stack.profiles, stack.messages)
        print(f"[名单] 有事实的人 {len(picked)} 个："
              + ("、".join(name for _, name in picked) or "（一个都没有）"))

    if not picked:
        print("[i] 没有可灌的人 —— 先跑画像刷新（事实从那里来）", file=sys.stderr)
        return 0

    _warn_about_cold(stack, picked, args)

    stats = stack.index.index_many(
        picked, rebuild=not args.no_rebuild, dry_run=args.dry_run
    )
    print(render_memory_index(stats))
    return 0


def _warn_about_cold(stack, picked, args) -> None:
    """灌之前说清楚：**daily 每天按热度收口，冷的人第二天 05:00 会被整片清掉**。

    这条不是"提醒一下"，是这条命令的实际有效期的界限。以前 docstring 把这句写成
    "人工补灌一个还没热起来的人的口子"，读的人会以为灌了就一直在 —— 而 daily 的
    `prune_except` 只认登记处里 IN/SHRUNK/PERMANENT 的人，手动灌的活不过一天。
    """
    try:
        admitted, held = sessions_in_rag(
            stack.profiles, stack.messages, registry_path=args.registry
        )
    except RagRegistryUnavailable as error:
        print(f"[!] {error}", file=sys.stderr)
        return
    picked_ids = {session_id for session_id, _ in picked}
    cold = [name for session_id, name in held if session_id in picked_ids]
    if not cold:
        return
    print(
        f"[提醒] 这 {len(cold)} 个人还没到热度（连热四周才进 RAG），"
        f"下一次 daily 会把他们的分区整片清掉："
        + "、".join(cold)
        + "\n        要长期留着，得等 weekly 把他们判进登记处。",
        file=sys.stderr,
    )


def _cmd_recall(stack, args) -> int:
    session = _resolve(stack, args.name)
    if session is None:
        return 1
    selection = stack.recall.recall(session.session_id, args.query, k=args.k)
    print(render_memory_recall(
        selection, who=session.display_name, query=" ".join(args.query.split())
    ))
    return 0


_COMMANDS = {
    "status": _cmd_status,
    "shrink": _cmd_shrink,
    "ask": _cmd_ask,
    "weekly": _cmd_weekly,
}

# 要嵌入 key 的那两条：**另装一套**（真嵌入 + sqlite-vec），跟生命周期那套不共用
_MEMORY_COMMANDS = {
    "ingest": _cmd_ingest,
    "recall": _cmd_recall,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in _MEMORY_COMMANDS:
        try:
            with build_index_stack(args.db, config_path=args.config) as stack:
                return _MEMORY_COMMANDS[args.command](stack, args)
        except MemoryNotConfigured as error:
            # 缺 key 就是 2 —— 跟这个项目里别的花钱入口同一个退出码
            print(f"[!] {error}", file=sys.stderr)
            return 2
    with build_rag_stack(
        args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
        registry_path=args.registry,
        weekly_periods=getattr(args, "weeks", 8),
        monthly_periods=getattr(args, "months", 12),
    ) as stack:
        return _COMMANDS[args.command](stack, args)


if __name__ == "__main__":
    raise SystemExit(main())
