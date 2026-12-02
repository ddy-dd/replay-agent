# src/infrastructure/persistence/map_cache_impl.py
"""SQLite 版地图缓存 —— 就是 plan §6.2 里那张 `map_cache`。

**为什么新建一张表、而不是塞进已有的表**（2026-10-23 你问过"建新表干啥"）：
`llm_call` / `job_run` 都是**流水**（一行一次调用，只写不改、是账），而这张是
**缓存**（同一个键覆盖写、会过期、可以整行删掉）—— 两种东西的生命周期正好相反。
往流水里写缓存，日志就没法当账对了；往缓存表里写流水，历史就只剩最后一次。
字段也只有四个，跟那两张表没有一格对得上。

时间用 `dump_ms` / `load_time`（跟别的表一个口径），**过期的行留着不删**：
`purge()` 是显式动作，谁跑谁决定 —— 隐式删除会让"这次怎么变慢了"没法解释。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.application.dtos.serialization import dump_ms, load_time

from src.infrastructure.persistence.sqlite_support import table_exists

_SCHEMA = """
CREATE TABLE IF NOT EXISTS map_cache (
    store      TEXT NOT NULL,
    cache_key  TEXT NOT NULL,
    value      TEXT NOT NULL,
    stored_at  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (store, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_map_cache_expires ON map_cache (expires_at);
"""


class SqliteMapCache:
    """跟别的仓储一个模子：同库、WAL、毫秒文本时间。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly=False) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
            # 只读时表可能还没有（一次都没查过地图），别在这里建表
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
            self._has_table = self._table_exists()
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._has_table = True

    def _table_exists(self) -> bool:
        return table_exists(self._conn, "map_cache")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteMapCache":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def get(self, store: str, key: str) -> str | None:
        if not self._has_table:
            return None
        row = self._conn.execute(
            "SELECT value, expires_at FROM map_cache WHERE store = ? AND cache_key = ?",
            (store, key),
        ).fetchone()
        if row is None:
            return None
        expires = load_time(row[1])
        # 过期的当没有：**不在这里删**（读写路径上删东西，一个并发写入就能锁住）
        if expires is not None and expires <= datetime.now():
            return None
        return str(row[0])

    def put(self, store: str, key: str, value: str, *, ttl_seconds: int) -> None:
        if not self._has_table:
            return
        now = datetime.now()
        self._conn.execute(
            "INSERT INTO map_cache (store, cache_key, value, stored_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(store, cache_key) DO UPDATE SET "
            "value = excluded.value, stored_at = excluded.stored_at, "
            "expires_at = excluded.expires_at",
            (
                store,
                key,
                value,
                dump_ms(now),
                dump_ms(now + timedelta(seconds=max(ttl_seconds, 0))),
            ),
        )
        self._conn.commit()

    def purge(self, *, now: datetime | None = None) -> int:
        if not self._has_table:
            return 0
        cursor = self._conn.execute(
            "DELETE FROM map_cache WHERE expires_at <= ?", (dump_ms(now or datetime.now()),)
        )
        self._conn.commit()
        return int(cursor.rowcount or 0)

    def count(self) -> int:
        if not self._has_table:
            return 0
        row = self._conn.execute("SELECT COUNT(*) FROM map_cache").fetchone()
        return int(row[0]) if row else 0


__all__ = ["SqliteMapCache"]
