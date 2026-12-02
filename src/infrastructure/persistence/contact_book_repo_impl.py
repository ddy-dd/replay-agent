# src/infrastructure/persistence/contact_book_repo_impl.py
"""SQLite 版联系人底册。和消息库、画像库共用同一个库文件。

表里**一个人一行**，被覆盖着用（不是流水账）—— 底册回答的是"现在我的通讯录里
有没有他"，不是"他哪天进来又哪天没了"。要留的历史只有 `first_seen_at` 一处。

`probed_at` / `last_message_at` / `probe_error` 只由探测写，`observe()` 一概不碰：
通讯录刷新负责"有哪些人、叫什么"，探测负责"聊没聊过"，两件事互不覆盖。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from src.application.dtos.serialization import dump_time, load_time

from src.domain.entities.known_contact import KnownContact
from src.domain.repositories.contact_book_repo import ContactBookRepository, RosterUpdate

_SCHEMA = """
CREATE TABLE IF NOT EXISTS known_contact (
    username        TEXT PRIMARY KEY,
    nick_name       TEXT NOT NULL DEFAULT '',
    remark          TEXT NOT NULL DEFAULT '',
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    last_message_at TEXT,
    probed_at       TEXT,
    probe_error     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_known_contact_last ON known_contact (last_message_at);
CREATE INDEX IF NOT EXISTS idx_known_contact_probe ON known_contact (probed_at);
"""

# 明确列出查询字段（不用 `SELECT *`）：行映射只认识这些。
_CONTACT_COLUMNS = (
    "username, nick_name, remark, first_seen_at, last_seen_at, "
    "last_message_at, probed_at, probe_error"
)


def _row_to_contact(row: sqlite3.Row) -> KnownContact:
    return KnownContact(
        username=row["username"],
        nick_name=row["nick_name"] or "",
        remark=row["remark"] or "",
        first_seen_at=load_time(row["first_seen_at"]),
        last_seen_at=load_time(row["last_seen_at"]),
        last_message_at=load_time(row["last_message_at"]),
        probed_at=load_time(row["probed_at"]),
        probe_error=row["probe_error"] or "",
    )


class SqliteContactBookRepository(ContactBookRepository):
    """联系人底册（和消息库共用一个 SQLite 文件）。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db") -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    @property
    def db_path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteContactBookRepository":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 端口实现 ----

    def observe(self, contacts: Sequence[KnownContact], *, now: datetime) -> RosterUpdate:
        if not contacts:
            return RosterUpdate(total=self.count())

        # 先把在册的 username 全捞出来。表最多几千行、每行几十字节，
        # 比按批分组拼 IN(...) 简单得多，也没有 SQLite 参数个数上限的坑。
        known = {row["username"] for row in self._conn.execute("SELECT username FROM known_contact")}
        stamp = dump_time(now)
        rows = [
            (c.username, c.nick_name, c.remark, stamp, stamp)
            for c in contacts
            if c.username
        ]
        with self._conn:
            self._conn.executemany(
                """INSERT INTO known_contact (username, nick_name, remark, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(username) DO UPDATE SET
                       nick_name    = excluded.nick_name,
                       remark       = excluded.remark,
                       last_seen_at = excluded.last_seen_at""",
                rows,
            )
        added = tuple(
            KnownContact(
                username=c.username,
                nick_name=c.nick_name,
                remark=c.remark,
                first_seen_at=now,
                last_seen_at=now,
            )
            for c in contacts
            if c.username and c.username not in known
        )
        return RosterUpdate(
            total=self.count(), added=added, refreshed=len(rows) - len(added)
        )

    def list_all(self) -> list[KnownContact]:
        rows = self._conn.execute(
            f"SELECT {_CONTACT_COLUMNS} FROM known_contact ORDER BY username"
        )
        return [_row_to_contact(row) for row in rows]

    def get(self, username: str) -> KnownContact | None:
        row = self._conn.execute(
            f"SELECT {_CONTACT_COLUMNS} FROM known_contact WHERE username = ?", (username,)
        ).fetchone()
        return _row_to_contact(row) if row else None

    def pending_probe(self, limit: int = 0) -> list[KnownContact]:
        # 按 username 排序：顺序固定，断点续跑时"这次探到哪了"才对得上号
        sql = (
            f"SELECT {_CONTACT_COLUMNS} FROM known_contact"
            " WHERE probed_at IS NULL ORDER BY username"
        )
        params: list[object] = []
        if limit > 0:
            sql += " LIMIT ?"
            params.append(limit)
        return [_row_to_contact(row) for row in self._conn.execute(sql, params)]

    def mark_probed(
        self,
        username: str,
        *,
        last_message_at: datetime | None,
        now: datetime,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """UPDATE known_contact
                      SET last_message_at = ?, probed_at = ?, probe_error = ''
                    WHERE username = ?""",
                (dump_time(last_message_at), dump_time(now), username),
            )

    def mark_probe_failed(self, username: str, *, error: str) -> None:
        # 只记原因，**不动 probed_at** —— 一次查询抖动不能被记成"这个人没聊过"，
        # 那就永久漏掉了。probed_at 还是空的，下轮自然会被重新探。
        with self._conn:
            self._conn.execute(
                "UPDATE known_contact SET probe_error = ? WHERE username = ?",
                (error, username),
            )

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM known_contact").fetchone()
        return int(row["n"])


__all__ = ["SqliteContactBookRepository"]
