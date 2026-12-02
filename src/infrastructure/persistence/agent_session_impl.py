# src/infrastructure/persistence/agent_session_impl.py
"""SQLite 版"待答状态" —— 一张 `agent_session`（2026-10-24）。

**为什么是新表**（你点头的）：

- `travel_session`（plan §6.5）是**旅游专用**的槽位/摘要，还没建；
- `job_run` 是**流水**（一行一次、只写不改），拿它当"当前状态"查起来既慢、语义也混
  （"哪一行才是现在等你回答的那个问题？"要靠时间猜）；
- 这一张是**一人一条、覆盖写、会过期**的状态，跟缓存和流水都不一样。

时间还是 `dump_ms` / `load_time`；过期的行 `get` 里当没有、`purge` 显式清。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.application.dtos.serialization import dump_ms, load_time

from src.application.ports.agent_session import AgentSession
from src.infrastructure.persistence.sqlite_support import table_exists

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_session (
    chat_id      TEXT PRIMARY KEY,
    question     TEXT NOT NULL,
    original     TEXT NOT NULL DEFAULT '',
    options_json TEXT NOT NULL DEFAULT '[]',
    asks         INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_session_expires ON agent_session (expires_at);
"""


class SqliteAgentSessionStore:
    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly=False) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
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
        return table_exists(self._conn, "agent_session")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteAgentSessionStore":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 读写 ----

    def get(self, chat_id: str) -> AgentSession | None:
        if not self._has_table or not chat_id:
            return None
        row = self._conn.execute(
            "SELECT chat_id, question, original, options_json, asks, created_at, expires_at"
            " FROM agent_session WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        expires = load_time(row["expires_at"])
        if expires is not None and expires <= datetime.now():
            return None
        return AgentSession(
            chat_id=str(row["chat_id"]),
            question=str(row["question"]),
            original=str(row["original"] or ""),
            options=_options(row["options_json"]),
            asks=int(row["asks"] or 0),
            created_at=load_time(row["created_at"]),
            expires_at=expires,
        )

    def start(self, session: AgentSession, *, ttl_seconds: int) -> None:
        if not self._has_table:
            return
        now = datetime.now()
        self._conn.execute(
            "INSERT INTO agent_session "
            "(chat_id, question, original, options_json, asks, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET "
            "question = excluded.question, original = excluded.original, "
            "options_json = excluded.options_json, asks = excluded.asks, "
            "created_at = excluded.created_at, expires_at = excluded.expires_at",
            (
                session.chat_id,
                session.question,
                session.original,
                json.dumps(list(session.options), ensure_ascii=False),
                session.asks,
                dump_ms(now),
                dump_ms(now + timedelta(seconds=max(ttl_seconds, 0))),
            ),
        )
        self._conn.commit()

    def clear(self, chat_id: str) -> None:
        if not self._has_table or not chat_id:
            return
        self._conn.execute("DELETE FROM agent_session WHERE chat_id = ?", (chat_id,))
        self._conn.commit()

    def purge(self, *, now: datetime | None = None) -> int:
        if not self._has_table:
            return 0
        cursor = self._conn.execute(
            "DELETE FROM agent_session WHERE expires_at <= ?", (dump_ms(now or datetime.now()),)
        )
        self._conn.commit()
        return int(cursor.rowcount or 0)


def _options(raw: object) -> tuple[str, ...]:
    try:
        value = json.loads(str(raw or "[]"))
    except (json.JSONDecodeError, TypeError):
        return ()
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


__all__ = ["SqliteAgentSessionStore"]
