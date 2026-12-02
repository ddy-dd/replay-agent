# src/infrastructure/persistence/agent_cache_impl.py
"""SQLite 版子 Agent 缓存 —— 一张 `agent_cache`（2026-10-24）。

**为什么又新建一张表、不塞进已有的**（跟 `map_cache` 当初的理由一个模子）：

- `map_cache` 存的是**地图**那几次调用的归一化结果，键是"接口 + 参数 + 今天"；
  这一张存的是**子 Agent 的结论**（一段 json + 摘要），键是"会话 + 子 Agent + 入参"。
  两边的失效口径也不一样（地图按天，这里按人机确认那一轮的时间窗），混在一张表里
  迟早会有人拿其中一套 TTL 去删另一套的行。
- `job_run` 是流水（一行一次、只写不改），这一张是缓存（覆盖写、可过期、可整行删）。

时间还是 `dump_ms` / `load_time`（跟别的表一个口径）。**过期的行不自动删**：
`purge()` 是显式动作，谁跑谁决定 —— 隐式删除会让"这次怎么变慢了"没法解释。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.application.dtos.serialization import dump_ms, load_time

from src.application.ports.agent_cache import AgentCacheEntry
from src.infrastructure.persistence.sqlite_support import table_exists


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_cache (
    scope      TEXT NOT NULL,
    tool       TEXT NOT NULL,
    cache_key  TEXT NOT NULL,
    payload    TEXT NOT NULL,
    digest     TEXT NOT NULL DEFAULT '',
    stored_at  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (scope, tool, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_agent_cache_expires ON agent_cache (expires_at);
"""


class SqliteAgentCache:
    """跟别的仓储一个模子：同库、WAL、毫秒文本时间。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly=False) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
            # 只读时表可能还没有（一次都没派过子 Agent）
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            self._has_table = self._table_exists()
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._has_table = True

    def _table_exists(self) -> bool:
        return table_exists(self._conn, "agent_cache")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteAgentCache":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 读写 ----

    def get(self, *, scope: str, tool: str, key: str) -> AgentCacheEntry | None:
        if not self._has_table:
            return None
        row = self._conn.execute(
            "SELECT payload, digest, stored_at, expires_at FROM agent_cache "
            "WHERE scope = ? AND tool = ? AND cache_key = ?",
            (scope, tool, key),
        ).fetchone()
        if row is None:
            return None
        expires = load_time(row["expires_at"])
        if expires is not None and expires <= datetime.now():
            return None
        return AgentCacheEntry(
            tool=tool,
            key=key,
            payload=str(row["payload"]),
            digest=str(row["digest"] or ""),
            scope=scope,
            stored_at=load_time(row["stored_at"]),
            expires_at=expires,
        )

    def put(self, entry: AgentCacheEntry, *, ttl_seconds: int) -> None:
        if not self._has_table:
            return
        now = datetime.now()
        self._conn.execute(
            "INSERT INTO agent_cache (scope, tool, cache_key, payload, digest, stored_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(scope, tool, cache_key) DO UPDATE SET "
            "payload = excluded.payload, digest = excluded.digest, "
            "stored_at = excluded.stored_at, expires_at = excluded.expires_at",
            (
                entry.scope,
                entry.tool,
                entry.key,
                entry.payload,
                entry.digest,
                dump_ms(now),
                dump_ms(now + timedelta(seconds=max(ttl_seconds, 0))),
            ),
        )
        self._conn.commit()

    def recent(self, *, scope: str, limit: int = 5) -> list[AgentCacheEntry]:
        if not self._has_table:
            return []
        rows = self._conn.execute(
            "SELECT tool, cache_key, payload, digest, stored_at, expires_at FROM agent_cache "
            "WHERE scope = ? AND expires_at > ? ORDER BY stored_at DESC LIMIT ?",
            (scope, dump_ms(datetime.now()), limit),
        )
        return [
            AgentCacheEntry(
                tool=str(row["tool"]),
                key=str(row["cache_key"]),
                payload=str(row["payload"]),
                digest=str(row["digest"] or ""),
                scope=scope,
                stored_at=load_time(row["stored_at"]),
                expires_at=load_time(row["expires_at"]),
            )
            for row in rows
        ]

    def clear(self, *, scope: str) -> int:
        if not self._has_table:
            return 0
        cursor = self._conn.execute("DELETE FROM agent_cache WHERE scope = ?", (scope,))
        self._conn.commit()
        return int(cursor.rowcount or 0)

    def purge(self, *, now: datetime | None = None) -> int:
        if not self._has_table:
            return 0
        cursor = self._conn.execute(
            "DELETE FROM agent_cache WHERE expires_at <= ?", (dump_ms(now or datetime.now()),)
        )
        self._conn.commit()
        return int(cursor.rowcount or 0)


__all__ = ["SqliteAgentCache"]
