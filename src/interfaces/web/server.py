# src/interfaces/web/server.py
"""后台管理的本地只读服务 —— 标准库 http.server，不加任何依赖。

它现在只干两件事：

1. `/api/*` 发 JSON（数据全来自 `DashboardUseCase`，见 `api.py`）；
2. 其余几个路由发 `web/dist` 里构建好的前端页面（React + Vite，构建产物是
   带哈希的 js/css，所以按文件名取就行）。

四条硬规矩：

1. **只绑 127.0.0.1**（默认值，想改得自己显式传 `--host`）。这不是"要不要加个
   密码"的问题：库里存着你和所有人的聊天原文，它就不该出现在局域网里。
2. **只读**：仓库和流水账都是用 `mode=ro` 打开的，页面读不坏正在跑的那轮任务。
3. **静态文件只认 `web/dist` 里的**，而且路径解析完必须还在那个目录里 ——
   不然一个 `../` 就能把整个项目（包括 config.toml，那里面有 key）读走。
4. **前端没构建就说清楚怎么办**，不发一个白屏的 index.html。

**一个连接一个线程**（`ThreadingHTTPServer`，跟 Tomcat 的模型一样）。原来用单线程
的 `HTTPServer`，浏览器"先连上、过一会儿再发请求"的那条空闲连接会把整个服务卡住
（实测点一下能卡几十秒）—— 一条连接不该等于整个服务。

SQLite 那三个只读连接本来就是 `check_same_thread=False` 开的，但**同一条连接上的
查询还是串行做**（`_api` 外面一把锁）：查询都是毫秒级，串行不拖慢什么；不串的话，
仓储里 `with conn:` 这种跨语句的用法会跟别的线程交错，那是查起来最难受的一类毛病。
静态文件不走锁，照常并发发。
"""

from __future__ import annotations

import gzip
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from src.application.dtos.dashboard import DEFAULT_LIMIT, DEFAULT_RUNS, CallFilters
from src.application.use_cases.dashboard import DashboardUseCase
from src.interfaces.web.api import (
    contact_brief_json,
    contact_page_json,
    log_json,
    me_json,
    run_page_json,
    runs_json,
)

# 仓库根 /web/dist —— 前端 `npm run build` 的产物就落在这儿
DEFAULT_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8763
# 左栏 / 「我对 xxx 的看法」列多少联系人。**0 = 全部**：原来卡在 50，第 51 个之后
# 的人左栏里根本没有入口，页面上也不说少了人。
CONTACT_LIST = 0
# 连上以后多久还没发请求就关掉（跟 Tomcat 的 connectionTimeout 一个意思）。
# 浏览器的预连接会"先连上、过一会儿再发"，不能让它一直占着；20 秒够任何真实
# 请求把第一行送到，又不会攒下一堆闲着的线程。
REQUEST_TIMEOUT = 20
# `/api/log` 一页最多给多少条。这条接口的行里带着**全文 prompt/response**，
# `?limit=1000000` 能让服务把整张调用账读进内存（2026-11-02 加上限）。
MAX_LIMIT = 500

# 页面路径**不在后端列名单**：只认前缀，其余的都交给 index.html，由页内路由
# （`web/src/router.ts`）自己认。这里原来抄了一份 `APP_ROUTES`，跟前端那份是两个
# 必须保持一致的地方 —— 加一个页面忘了改这里，那个地址就会在服务端被 404 掉，
# 而前端明明认得它。
#
# 打错的地址不会因此变成"一个看着正常的页面"：前端有 `NotFound` 那一档，页面
# 会直说"没有这个页面：/xxx"（地址栏就是真相）。真正需要挡的是 `/api/` 和
# `/assets/`（路径是外面来的，见 `_inside_dist`），那两条在下面各自处理。

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def _int(raw: list[str] | None, default: int = 0) -> int:
    """查询串里的整数。看不懂就当没写 —— 页面上宁可用默认值，也别 500。

    **只认纯 ASCII 数字**（可带正负号）：Python 的 `int()` 还会接受 `1_0` 这种
    下划线写法，于是 `/api/run/1_0` 在后端读成 10、前端 `parseInt` 读成 1 ——
    同一行地址在两处是两个 id，一边能打开、另一边说"没有这一轮"。
    """
    if not raw:
        return default
    text = str(raw[0]).strip()
    digits = text[1:] if text[:1] in ("+", "-") else text
    if not digits.isascii() or not digits.isdigit():
        return default
    return int(text)


def _text(raw: list[str] | None) -> str:
    return str(raw[0]).strip() if raw else ""


def _flag(raw: list[str] | None) -> bool:
    """查询串里的布尔。**只认这几种真值**（2026-11-02 修）。

    以前是 `bool(_text(...))`：`?failed=0` 的字符串 "0" 是真值，于是"只看失败的"
    —— 跟直觉正好相反。
    """
    return _text(raw).lower() in ("1", "true", "yes", "on")


def _filters(params: dict[str, list[str]]) -> CallFilters:
    return CallFilters(
        purpose_prefix=_text(params.get("purpose")),
        contact=_text(params.get("contact")),
        only_failed=_flag(params.get("failed")),
        days=_int(params.get("days")),
        # 上限：本该只是分页，`limit=1000000` 会把整张调用账（含全文）读进内存
        limit=min(max(_int(params.get("limit"), DEFAULT_LIMIT), 1), MAX_LIMIT),
        offset=max(_int(params.get("offset")), 0),
    )


def make_handler(use_case: DashboardUseCase, dist: Path) -> type[BaseHTTPRequestHandler]:
    # 所有请求线程共用同一组只读连接：**同一时刻只让一个请求碰库**。
    # 锁只包住取数那一步；json.dumps 和静态文件都在锁外，互不排队。
    db_lock = threading.Lock()

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "reply-agent-dashboard"

        def setup(self) -> None:
            super().setup()
            # 这一段只用来等请求行：真正的请求连上就发，等不到就是在预连接。
            # 请求行一到（parse_request）就恢复成不限制 —— 大响应写到一半被
            # 超时掐掉，比留一条空闲连接糟糕得多。
            self.connection.settimeout(REQUEST_TIMEOUT)

        def parse_request(self) -> bool:
            self.connection.settimeout(None)
            return super().parse_request()

        def do_GET(self) -> None:  # noqa: N802 —— BaseHTTPRequestHandler 的约定
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            params = parse_qs(parsed.query, keep_blank_values=False)
            # 这次请求是不是已经把状态行/响应头写出去了。**写出去之后就不能再补一个
            # 500**：那会是同一个连接上的第二份响应，客户端只认第一份（而且常伴随
            # BrokenPipe traceback）。
            self._responded = False
            try:
                # `/api`（没结尾斜杠）也算接口——以前它落到静态那里，返回 200 + index.html，
                # 用 curl 排查时会以为是"接口活着但返回 HTML"（2026-11-02 修）
                if path == "/api" or path.startswith("/api/"):
                    with db_lock:
                        payload, status = self._api(path, params)
                    self._send_json(payload, status)
                else:
                    self._send_static(path)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # 客户端先走了（刷新 / 关页面）：没有"再回一个错误"的地方
                self.close_connection = True
            except Exception as e:  # noqa: BLE001 —— 页面炸了也得让人看见为什么
                if self._responded:
                    # 数据没取完就炸了，但状态行已经发出去：真相只能写到控制台。
                    # 再发一份 JSON 只会把连接写坏，让日志里多一段看不懂的 traceback。
                    self.close_connection = True
                    sys.stdout.write(
                        f"[后台管理] {path} 写到一半炸了：{type(e).__name__}: {e}\n"
                    )
                    return
                # 还没发任何东西：出错也走 JSON，前端统一一个错误出口，比"有时候是
                # HTML 有时候是 JSON"好收拾
                try:
                    self._send_json({"error": f"{type(e).__name__}: {e}"}, 500)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True

        # ---- API ----

        def _api(self, path: str, params: dict[str, list[str]]) -> tuple[dict, int]:
            if path == "/api/log":
                return log_json(use_case.log_page(_filters(params))), 200
            if path == "/api/runs":
                return runs_json(
                    use_case.runs(
                        limit=min(max(_int(params.get("limit"), DEFAULT_RUNS), 1), MAX_LIMIT)
                    )
                ), 200
            if path.startswith("/api/run/"):
                raw = path[len("/api/run/"):]
                page = use_case.run_page(_int([raw]))
                if page is None:
                    return {"error": f"没有这一轮任务：{raw or '（地址里没给 id）'}"}, 404
                return run_page_json(page), 200
            if path == "/api/me":
                # 「我对 xxx 的看法」直接取关系卡（跟联系人列表同一份、同一个上限）：
                # 页面不用再挨个请求，口径也只有一处。
                return me_json(
                    use_case.me(), use_case.contacts(limit=CONTACT_LIST)
                ), 200
            if path == "/api/contacts":
                return {"contacts": [
                    contact_brief_json(p) for p in use_case.contacts(limit=CONTACT_LIST)
                ]}, 200
            if path.startswith("/api/contact/"):
                session_id = path[len("/api/contact/"):]
                version = _int(params.get("version")) or None
                page = use_case.contact_page(session_id, version=version)
                if page is None:
                    return {"error": f"没有这个会话的画像：{session_id}"}, 404
                return contact_page_json(page, use_case.chain(page)), 200
            return {"error": f"没有这个接口：{path}"}, 404

        def _send_json(self, payload: dict, status: int) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            # **大响应压一下**：`/api/runs` 带 detail（30 轮）实测 ~700KB，
            # `/api/log` 默认 100 行 ~580KB —— 本地页面也犯不着每次都传这么多。
            # 浏览器 fetch 自带 `Accept-Encoding: gzip`，解压是透明的。
            body, encoding = raw, ""
            if len(raw) > 2048 and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(raw, compresslevel=6)
                encoding = "gzip"
            self._responded = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if encoding:
                self.send_header("Content-Encoding", encoding)
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        # ---- 前端页面 ----

        def _send_static(self, path: str) -> None:
            if path in ("/favicon.ico", "/favicon.svg"):
                favicon = dist / path.lstrip("/")
                if favicon.is_file():
                    return self._send_file(favicon)
                # 没有图标就干脆回 204（无内容）—— 回 404 只会往控制台刷一行红字
                self._responded = True
                self.send_response(204)
                self.end_headers()
                return
            if path.startswith("/assets/"):
                target = self._inside_dist(path)
                if target is None or not target.is_file():
                    return self._send_json({"error": f"没有这个文件：{path}"}, 404)
                return self._send_file(target)
            # 其余一律交给前端（含打错的地址：页内路由会给一个 NotFound 页面）
            return self._send_file(dist / "index.html", fallback=self._no_build)

        def _inside_dist(self, path: str) -> Path | None:
            """把 URL 路径落成 dist 里的文件，**落不到 dist 里就返回 None**。

            这是唯一值得防的一件事：路径是外面来的。`resolve()` 之后再比一次，
            `/assets/../../config.toml` 这类就出不了那个目录。
            """
            target = (dist / path.lstrip("/")).resolve()
            return target if target.is_relative_to(dist.resolve()) else None

        def _no_build(self) -> None:
            self._send_json({
                "error": "前端还没构建。先跑一次：cd web && npm install && npm run build"
            }, 503)

        def _send_file(self, target: Path, fallback=None) -> None:
            try:
                body = target.read_bytes()
            except OSError:
                if fallback is not None:
                    return fallback()
                return self._send_json({"error": f"读不了：{target}"}, 500)
            ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
            self._responded = True
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            text = fmt % args
            if text.startswith("Request timed out"):
                # 预连接到点被关掉，是上面那个超时在干活，不是错误；不刷屏
                return
            # 默认会往 stderr 打一行访问日志。留着，但前面加个前缀 —— 跟任务的
            # 日志混在一起时，得看得出这行是页面来的。**一次写完整行**：
            # 现在是多线程，print 会被拆成几次写，两行日志会绞在一起。
            sys.stdout.write(f"[后台管理] {self.address_string()} {text}\n")

    return DashboardHandler


class DashboardServer:
    """包一层，为了让测试能在 0 号端口起、抢到端口后再问它要真实端口。"""

    def __init__(
        self,
        use_case: DashboardUseCase,
        *,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        dist: Path = DEFAULT_DIST,
    ) -> None:
        self.dist = Path(dist)
        self._httpd = ThreadingHTTPServer((host, port), make_handler(use_case, self.dist))
        self.host, self.port = self._httpd.server_address[0], self._httpd.server_address[1]

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def built(self) -> bool:
        return (self.dist / "index.html").is_file()

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
