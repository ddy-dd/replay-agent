# src/infrastructure/persistence/call_log_impl.py
"""SQLite 版调用流水账。

跟别的仓储一样是**一张表 + 一个文件**（不是另一套数据库）：后台管理要按时间把
"调用、画像变化、分析链路"摆在一起看，分家就得两边对时间戳，还不如同库同连接。

两个细节：

- `readonly=True` 时用 `mode=ro` 打开 —— 后台管理是**只读**的，它不可能把正在
  跑的那轮任务写坏（跑任务时也能放心开页面看）。
- 时间存 `YYYY-MM-DD HH:MM:SS.sss` 文本（排序即时间序），**精确到毫秒**，
  库别处只到秒。理由是"一轮任务怎么归到自己的调用"：靠的是 `job_run` 那两列划出的
  时间窗（见端口里的说明），两轮的边界落在同一秒里时，只到秒就分不出那一秒的调用
  该算谁 —— 于是两边都算。毫秒是**定宽**的（永远三位），所以文本比较照样成立。
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from src.application.dtos.serialization import dump_ms, load_time

from src.application.ports.llm_call_log import CONTACT_SENTINELS, CallRecord, CallStat
from src.infrastructure.persistence.sqlite_support import table_exists

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_call (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                TEXT NOT NULL,
    purpose           TEXT NOT NULL,
    model             TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
    elapsed_ms        INTEGER NOT NULL DEFAULT 0,
    ok                INTEGER NOT NULL DEFAULT 1,
    error             TEXT NOT NULL DEFAULT '',
    prompt            TEXT NOT NULL DEFAULT '',
    response          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_llm_call_at ON llm_call (at);
CREATE INDEX IF NOT EXISTS idx_llm_call_purpose ON llm_call (purpose);
"""

_COLUMNS = (
    "at, purpose, model, prompt_tokens, completion_tokens, cache_hit_tokens, "
    "cache_miss_tokens, elapsed_ms, ok, error, prompt, response"
)


def _like(value: str) -> str:
    """拼进 LIKE 的字面量，先把通配符转义掉。

    **不改写在 SQL 里**：昵称是用户自己起的，`小_睡` 里的 `_` 在 LIKE 里是
    "任意一个字"，于是筛"小_睡"会连带筛出"小a睡" —— 页面给的是错的一列，
    而且看着完全正常，没人会怀疑到那个下划线上。
    """
    for char in ("\\", "%", "_"):
        value = value.replace(char, f"\\{char}")
    return value


class SqliteCallLog:
    """把每次调用写进本地库；读的口子给后台管理用。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly: bool = False) -> None:
        self._path = Path(db_path).expanduser()
        # 写锁：可写连接允许跨线程（见下面），写只有 `record()` 一处，用它串起来。
        self._write_lock = threading.Lock()
        if readonly:
            # 只读连接：**打不开就是不让你看**，别悄悄降级成可写（那样"只读"就是句空话）。
            # 允许跨线程用：网页服务在自己的线程里跑，标准库默认禁止跨线程，
            # 而只读连接不存在"写坏东西"这回事 —— 那条限制在这里只会碍事。
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            # 只读时不建表，所以表可能压根还没有（一次模型调用都没记过）。
            # 这种情况由 available() 如实回答，读的接口一律给空的 ——
            # 硬查会抛"no such table"，页面就白了。
            self._has_table_cache = False
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # **允许跨线程用**（2026-11-01）：入口那一档的客户端是装配期建好的，
        # 而企业微信把整条处理丢进 `asyncio.to_thread` —— 默认的
        # `check_same_thread=True` 会让每一次记账抛 ProgrammingError，被
        # `llm_adapter._log_call` 吞成一行 "[记账失败]"：功能不炸，但**入口模型
        # 花的钱一笔都进不了后台**。写只有 `record()` 一处，用一把锁串起来。
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._has_table_cache = True
        if not readonly:
            self._conn.execute("PRAGMA journal_mode=WAL")
            # 一个进程里可能有不止一个客户端在写（抽事实一个、渲染一个），
            # 撞上了等一会儿，别直接抛"database is locked"
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # ---- 生命周期 ----

    def _table_exists(self) -> bool:
        return table_exists(self._conn, "llm_call")

    @property
    def _has_table(self) -> bool:
        """表在不在。**还没建出来的话，每次问都重查一次**。

        后台是先起来的、第一笔调用是后来的。把"启动那一刻没有"缓存成永久 False，
        页面就一直显示"还没有任何调用"，得重启服务才恢复 —— 2026-11-02 修。
        """
        if not self._has_table_cache:
            self._has_table_cache = self._table_exists()
        return self._has_table_cache

    def available(self) -> bool:
        return self._has_table

    @property
    def db_path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteCallLog":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 写 ----

    def record(self, call: CallRecord) -> None:
        with self._write_lock:
            self._conn.execute(
                f"INSERT INTO llm_call ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dump_ms(call.at or datetime.now()),
                    call.purpose,
                    call.model,
                    call.prompt_tokens,
                    call.completion_tokens,
                    call.cache_hit_tokens,
                    call.cache_miss_tokens,
                    call.elapsed_ms,
                    int(call.ok),
                    call.error,
                    call.prompt,
                    call.response,
                ),
            )
            self._conn.commit()

    # ---- 读 ----

    def recent(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        purpose_prefix: str = "",
        contact: str = "",
        since: datetime | None = None,
        until: datetime | None = None,
        only_failed: bool = False,
    ) -> list[CallRecord]:
        if not self._has_table:
            return []
        where, params = _where(
            purpose_prefix=purpose_prefix, contact=contact, since=since, until=until,
            only_failed=only_failed,
        )
        sql = f"SELECT {_COLUMNS} FROM llm_call{where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?"
        params += [limit, offset]
        return [_row_to_record(row) for row in self._conn.execute(sql, params)]

    def summary(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> list[CallStat]:
        if not self._has_table:
            return []
        where, params = _where(
            purpose_prefix=purpose_prefix, contact=contact, since=since, until=until,
            only_failed=only_failed,
        )
        sql = (
            "SELECT purpose, COUNT(*) AS calls, "
            "SUM(CASE WHEN ok = 0 THEN 1 ELSE 0 END) AS failed, "
            "SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens, "
            "SUM(cache_hit_tokens) AS cache_hit_tokens, SUM(cache_miss_tokens) AS cache_miss_tokens "
            f"FROM llm_call{where}"
            " GROUP BY purpose ORDER BY SUM(prompt_tokens + completion_tokens) DESC"
        )
        return [_row_to_stat(row) for row in self._conn.execute(sql, params)]

    def by_day(
        self,
        *,
        days: int = 7,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> list[tuple[str, int, int]]:
        """近 N 天每天一行。**没调用的那天也要出现**（补 0）——

        否则图上那根柱子会自己"挪"到隔壁，看着像涨了。

        **筛选条件跟列表同一套**（2026-11-02）：以前这个数一个筛选都不看 ——
        旁边列表筛了人/用途/失败，上面的柱子还是全库的，两个口径对不上。
        """
        start = (datetime.now() - timedelta(days=max(days - 1, 0))).date()
        if not self._has_table:
            return [((start + timedelta(days=offset)).isoformat(), 0, 0) for offset in range(days)]
        where, params = _where(
            purpose_prefix=purpose_prefix, contact=contact, only_failed=only_failed,
        )
        rows = {
            row["day"]: (int(row["calls"]), int(row["tokens"] or 0))
            for row in self._conn.execute(
                "SELECT substr(at, 1, 10) AS day, COUNT(*) AS calls, "
                "SUM(prompt_tokens + completion_tokens) AS tokens "
                f"FROM llm_call{where} AND at >= ? GROUP BY day",
                [*params, f"{start.isoformat()} 00:00:00"],
            )
        }
        return [
            ((start + timedelta(days=offset)).isoformat(), *rows.get(
                (start + timedelta(days=offset)).isoformat(), (0, 0)
            ))
            for offset in range(days)
        ]

    def count(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        purpose_prefix: str = "",
        contact: str = "",
        only_failed: bool = False,
    ) -> int:
        if not self._has_table:
            return 0
        # 筛选条件跟 recent 是同一套（就一个条件字符串，别两处各写一遍 ——
        # 一旦分叉，"共 N 条"和列表会对不上，翻页会翻出空页）
        where, params = _where(
            purpose_prefix=purpose_prefix, contact=contact, since=since, until=until,
            only_failed=only_failed,
        )
        row = self._conn.execute(f"SELECT COUNT(*) AS n FROM llm_call{where}", params).fetchone()
        return int(row["n"])


def _where(
    *,
    purpose_prefix: str = "",
    contact: str = "",
    since: datetime | None = None,
    until: datetime | None = None,
    only_failed: bool = False,
) -> tuple[str, list[object]]:
    """筛选条件拼成 SQL 片段。`recent` 和 `count` 共用 —— 各写一遍迟早会分叉。"""
    sql = " WHERE 1 = 1"
    params: list[object] = []
    if purpose_prefix:
        sql += " AND purpose LIKE ? ESCAPE '\\'"
        params.append(f"{_like(purpose_prefix)}%")
    if contact:
        # 认人的口径见 CallRecord.contact：`extract:妈妈`、`reply:妈妈:retry` 都算。
        # **`#` 那一路不能漏**（2026-11-01）：工具循环写的是 `reply:妈妈#turn1`
        # （`tool_loop` 用 `#` 挂轮次），前两个 LIKE 都不命中 —— 于是回复链、主 Agent、
        # 旅游排行程这些最花钱的调用，在"按人筛"里一条都看不到，而同一行的 `contact`
        # 又显示着这个人。端口注释里警告过的"两处口径对不上"就是这里。
        exact = _like(contact)
        sql += (
            " AND (purpose LIKE ? ESCAPE '\\'"
            " OR purpose LIKE ? ESCAPE '\\'"
            " OR purpose LIKE ? ESCAPE '\\')"
        )
        params += [f"%:{exact}", f"%:{exact}:%", f"%:{exact}#%"]
        if contact in CONTACT_SENTINELS:
            # 拿保留字当人名查：这些调用归的是"公共"那一桶（见 CallRecord.contact），
            # 不该被某个名字筛出来。不加这一条，`contact="reply"` 会把
            # `judge:reply` 全捞出来 —— 页面上"公共 6 条"和"reply 名下 6 条"
            # 同时成立，看着就对不上。
            sql += " AND 0"
    if since is not None:
        sql += " AND at >= ?"
        params.append(dump_ms(since))
    if until is not None:
        # 闭区间的那一头。一轮任务用它框住"这段时间里的调用" ——
        # 没有它，"这轮花了多少"就得靠"从现在往回看"猜，会把下一轮算进来。
        # 两头都算（`<=`）是安全的：两边都到毫秒（见 `_dump`），挨着的两轮
        # `A.finished_at < B.started_at` 是真的先后，一笔调用只落在一头的窗里。
        sql += " AND at <= ?"
        params.append(dump_ms(until))
    if only_failed:
        sql += " AND ok = 0"
    return sql, params


def _row_to_record(row: sqlite3.Row) -> CallRecord:
    return CallRecord(
        purpose=row["purpose"],
        model=row["model"],
        at=load_time(row["at"]),
        prompt_tokens=int(row["prompt_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        cache_hit_tokens=int(row["cache_hit_tokens"]),
        cache_miss_tokens=int(row["cache_miss_tokens"]),
        elapsed_ms=int(row["elapsed_ms"]),
        ok=bool(row["ok"]),
        error=row["error"],
        prompt=row["prompt"],
        response=row["response"],
    )


def _row_to_stat(row: sqlite3.Row) -> CallStat:
    return CallStat(
        purpose=row["purpose"],
        calls=int(row["calls"]),
        failed=int(row["failed"] or 0),
        prompt_tokens=int(row["prompt_tokens"] or 0),
        completion_tokens=int(row["completion_tokens"] or 0),
        cache_hit_tokens=int(row["cache_hit_tokens"] or 0),
        cache_miss_tokens=int(row["cache_miss_tokens"] or 0),
    )


__all__ = ["SqliteCallLog"]
