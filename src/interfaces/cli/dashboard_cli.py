# src/interfaces/cli/dashboard_cli.py
"""命令行入口：开一个本地只读页面，看每次调用花了多少、画像怎么一版版长的。

    # 默认 http://127.0.0.1:8763
    .venv/bin/python -m src.interfaces.cli.dashboard_cli

    # 端口被占了就换一个
    .venv/bin/python -m src.interfaces.cli.dashboard_cli --port 9000

    # 换个库看（比如备份出来的那份）
    .venv/bin/python -m src.interfaces.cli.dashboard_cli --db /tmp/备份.db

**不联网、不写库、不要 API key**：它只是把已经躺在 SQLite 里的东西摆出来。
所以任务跑着的时候也可以开着 —— 只读连接读不坏那轮任务。

页面是个 React 应用（`web/`），**第一次要先构建**（之后改了前端才需要再跑）：

    cd web && npm install && npm run build

没构建的话接口照样能用，浏览器打开只会看到一个 503 并告诉你上面这条命令。
"""

from __future__ import annotations

import argparse
import sys

from src.infrastructure.config import DEFAULT_DB_PATH
from src.interfaces.stacks.dashboard import DashboardUnavailable, build_dashboard
from src.interfaces.web.server import DEFAULT_HOST, DEFAULT_PORT, DashboardServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="本地只读页面：调用流水 / 画像版本 / 分析链路")
    parser.add_argument("--host", default=DEFAULT_HOST,
                        help=f"绑哪个地址（默认 {DEFAULT_HOST}）。**别绑 0.0.0.0** —— "
                             f"页面上有聊天原文，绑上去整个局域网都能看")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"端口（默认 {DEFAULT_PORT}；被占了就换一个）")
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        stack = build_dashboard(args.db, config_path=args.config)
    except DashboardUnavailable as e:
        print(str(e), file=sys.stderr)
        return 2

    with stack:
        server = DashboardServer(stack.use_case, host=args.host, port=args.port)
        print(f"后台管理：{server.url}　（Ctrl-C 退出）")
        print(f"库：{stack.db_path}（只读）")
        if not server.built:
            # 页面是前端构建出来的，没构建的话打开只能看到一个 503 —— 与其让人
            # 对着浏览器猜，不如在这儿把该跑的命令打出来
            print(f"[!] 前端还没构建（{server.dist} 里没有 index.html）：\n"
                  f"    cd web && npm install && npm run build\n"
                  f"    接口本身是好的，可以先 curl http://127.0.0.1:{server.port}/api/log",
                  file=sys.stderr)
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print(f"[!] 你绑到了 {args.host}：这个页面上有聊天原文，"
                  f"请确认这个网段里只有你自己。", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n[退出] 页面关了，库没动过。")
        finally:
            server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
