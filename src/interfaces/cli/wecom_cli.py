# src/interfaces/cli/wecom_cli.py
"""企业微信机器人入口 —— 跑起来是一个常驻进程，Ctrl-C 停。

在项目根目录执行::

    .venv/bin/python -m src.interfaces.cli.wecom_cli

它会用 config.toml 里 `[wecom]` 的 bot_id / secret 连上
`wss://openws.work.weixin.qq.com`，然后：用户在机器人单聊里发
「帮我回复 小红 关于 借钱」，机器人先回一句"收到，正在想…"，算完再把结果补上。

**没配 bot_id / secret 退 2**（跟没配 API key 的入口一个规矩），
不假装连上了什么。测试阶段用时才起，不挂 launchd。

想先看这句话会被怎么答、又不想花钱：用 `bot_cli --no-ask`，那条入口是免费的。
"""

from __future__ import annotations

import argparse
import sys

from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.infrastructure.config import (
    load_config,
    missing_key_hint,
    missing_wecom_hint,
)
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.interfaces.wecom.bot_service import build_bot


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="企业微信智能机器人（长连接）：收一句话，回一段建议"
    )
    parser.add_argument("--db", default=None, help="本地 SQLite 路径（默认跟 config.toml）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    parser.add_argument("--no-sync", action="store_true", help="回答前不拉新消息")
    parser.add_argument("--resync", type=int, default=DEFAULT_RESYNC_WINDOW, metavar="N",
                        help=f"回答前重拉最近 N 条消息（默认 {DEFAULT_RESYNC_WINDOW}，0 = 只增量拉新的）")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT,
                        help=f"给几条候选（默认 {DEFAULT_COUNT}）")
    parser.add_argument("--context", type=int, default=DEFAULT_CONTEXT,
                        help=f"带多少条最近对话当上下文（默认 {DEFAULT_CONTEXT}）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.config)

    # 两把都得有：没机器人凭证连不上；没模型 key 连上了也只能回"没配 key"
    if not config.wecom_ready:
        print(missing_wecom_hint(), file=sys.stderr)
        return 2
    if not config.llm_ready:
        print(missing_key_hint(), file=sys.stderr)
        return 2

    bot = build_bot(
        config,
        db_path=args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
        sync=not args.no_sync,
        resync=args.resync,
        count=args.count,
        context=args.context,
    )

    @bot.on("authenticated")
    def _authenticated() -> None:
        print("[已连上] 在机器人单聊里发「帮我回复 小红 关于 借钱」；Ctrl-C 停。", flush=True)

    print("[连接中] wss://openws.work.weixin.qq.com …", flush=True)
    try:
        bot.run()      # 内部建事件循环；Ctrl-C 会断开后回来
    except Exception as exc:
        # 连不上（bot_id/secret 填错、网络不通）不该甩一段 traceback 给人猜
        print(f"[!] 连接失败：{type(exc).__name__}：{exc}", file=sys.stderr)
        return 1
    finally:
        if bot.is_connected:
            bot.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
