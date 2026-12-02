# src/infrastructure/persistence/travel_session_impl.py
"""`travel_session` 的 SQLite 实现（跟别的仓储共用一个库文件）。

一个会话一行（`chat_id` 主键）：同一时间只有一趟活跃行程，另起一趟就整行覆盖 ——
所以**不需要 id、也不需要"多趟并存"**。plan §6.5 里那张表的原样是 `id` 主键 +
`sender`，这里按"一个会话一趟"收窄了：真要同时排两个地方，那本来也该是两个会话。

`travel_session` 与 `agent_session` 的区别见 `application/ports/travel_session.py`
的文件头（一句话：一个是一问一答的状态，一个是这趟行程的底稿）。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from src.application.dtos.serialization import dump_time, load_time

from src.domain.entities.travel_session import TravelSession, TravelSlots

_SCHEMA = """
CREATE TABLE IF NOT EXISTS travel_session (
    chat_id     TEXT PRIMARY KEY,
    contact     TEXT NOT NULL DEFAULT '',
    slots_json  TEXT NOT NULL DEFAULT '{}',
    turns_json  TEXT NOT NULL DEFAULT '[]',
    plan_text   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'collecting',
    updated_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_travel_expires ON travel_session (expires_at);
"""


class SqliteTravelSessionStore:
    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly: bool = False) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
            # 入口每句话只读一次（"这个会话有没有进行中的行程"），只读连接不建表、
            # 不会跟正在跑的 daily 抢写锁。
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
        else:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._path)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteTravelSessionStore":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def get(self, chat_id: str) -> TravelSession | None:
        row = self._conn.execute(
            "SELECT chat_id, contact, slots_json, turns_json, plan_text, status,"
            " updated_at, expires_at FROM travel_session WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        return _row_to_session(row) if row else None

    def save(self, session: TravelSession) -> None:
        now = session.updated_at or datetime.now()
        expires = session.expires_at or now
        with self._conn:
            self._conn.execute(
                """INSERT INTO travel_session
                       (chat_id, contact, slots_json, turns_json, plan_text, status,
                        updated_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                       contact    = excluded.contact,
                       slots_json = excluded.slots_json,
                       turns_json = excluded.turns_json,
                       plan_text  = excluded.plan_text,
                       status     = excluded.status,
                       updated_at = excluded.updated_at,
                       expires_at = excluded.expires_at""",
                (
                    session.chat_id,
                    session.contact,
                    json.dumps(_slots_json(session.slots), ensure_ascii=False),
                    json.dumps(list(session.turns), ensure_ascii=False),
                    session.plan_text,
                    session.status,
                    dump_time(now),
                    dump_time(expires),
                ),
            )

    def clear(self, chat_id: str) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM travel_session WHERE chat_id = ?", (chat_id,))

    def purge(self) -> int:
        """清掉过期行。**按库里现在的时间**算，跟调用方传什么都不相干。"""
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM travel_session WHERE expires_at <= ?",
                (dump_time(datetime.now()),),
            )
        return cursor.rowcount or 0


def _slots_json(slots: TravelSlots) -> dict[str, object]:
    return {
        "destination": slots.destination,
        "origin": slots.origin,
        "when": slots.when,
        "days": slots.days,
        "budget": slots.budget,
        "constraints": list(slots.constraints),
    }


def _slots_of(raw: str) -> TravelSlots:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return TravelSlots()
    if not isinstance(data, dict):
        return TravelSlots()
    return TravelSlots(
        destination=str(data.get("destination") or ""),
        origin=str(data.get("origin") or ""),
        when=str(data.get("when") or ""),
        days=int(data.get("days") or 0),
        budget=str(data.get("budget") or ""),
        constraints=tuple(str(item) for item in (data.get("constraints") or []) if str(item)),
    )


def _turns_of(raw: str) -> tuple[str, ...]:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return ()
    return tuple(str(item) for item in data if str(item).strip()) if isinstance(data, list) else ()


def _row_to_session(row: sqlite3.Row) -> TravelSession:
    return TravelSession(
        chat_id=row["chat_id"],
        contact=row["contact"] or "",
        slots=_slots_of(row["slots_json"]),
        turns=_turns_of(row["turns_json"]),
        plan_text=row["plan_text"] or "",
        status=row["status"] or "collecting",
        updated_at=load_time(row["updated_at"]),
        expires_at=load_time(row["expires_at"]),
    )


__all__ = ["SqliteTravelSessionStore"]
