# src/infrastructure/persistence/job_run_impl.py
"""SQLite 版任务流水。

跟 `call_log_impl` 一个模子：同库同连接、时间存 `YYYY-MM-DD HH:MM:SS.sss` 文本
（**毫秒**，排序即时间序）、只读时用 `mode=ro` 打开（后台管理是只读的，跑任务时
也能放心开着看）。跟 `llm_call` 一样精确到毫秒，理由见 `payloads.dump_ms`。

`detail` 存 JSON 文本，`ensure_ascii=False` —— 为了**人在 sqlite3 里看得懂**：
要拿这一行跟命令行日志对的时候，一屏 `\\u5988\\u5988` 就没法对了。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from src.application.dtos.serialization import dump_ms, load_time

from src.application.ports.job_run_log import JobRun
from src.infrastructure.persistence.sqlite_support import table_exists

_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    error       TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_job_run_started ON job_run (started_at);
CREATE INDEX IF NOT EXISTS idx_job_run_kind ON job_run (kind);
"""

_COLUMNS = "kind, started_at, finished_at, error, detail_json"


def _dumps(detail: Mapping[str, Any] | None) -> str:
    return json.dumps(dict(detail or {}), ensure_ascii=False, default=str)


def _loads(text: str) -> dict[str, Any]:
    """读不回来就给空的。

    这是本流水账，不是账本本体 —— 一行 JSON 坏了不该让整个页面白掉。坏掉的那行
    在 sqlite3 里打开还看得见原文。
    """
    try:
        value = json.loads(text or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


class SqliteJobRunLog:
    """把每一轮任务写进本地库；读的口子给后台管理用。"""

    def __init__(
        self, db_path: str | Path = "data/reply_agent.db", *, readonly: bool = False
    ) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
            # 同 call_log_impl：打不开就是不让你看，别悄悄降级成可写。
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            # 只读时不建表，所以表可能压根还没有（一轮都没跑过）。
            self._has_table_cache = False
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._has_table_cache = True
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ---- 生命周期 ----

    def _table_exists(self) -> bool:
        return table_exists(self._conn, "job_run")

    @property
    def _has_table(self) -> bool:
        """表在不在。**还没建出来的话，每次问都重查一次**。

        后台是先起来的、第一轮任务建表是后来的（`build_dashboard` 允许启动时没表）。
        把"启动那一刻没有"缓存成永久 False，页面就一直显示"还没有任何一轮"，
        得重启服务才恢复 —— 2026-11-02 修。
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

    def __enter__(self) -> "SqliteJobRunLog":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 写 ----

    def start(self, kind: str, *, at: datetime | None = None) -> int:
        cursor = self._conn.execute(
            "INSERT INTO job_run (kind, started_at) VALUES (?, ?)",
            (kind, dump_ms(at or datetime.now())),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def finish(
        self,
        run_id: int,
        *,
        at: datetime | None = None,
        error: str = "",
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            "UPDATE job_run SET finished_at = ?, error = ?, detail_json = ? WHERE id = ?",
            (dump_ms(at or datetime.now()), error, _dumps(detail), run_id),
        )
        self._conn.commit()

    # ---- 读 ----

    def get(self, run_id: int) -> JobRun | None:
        if not self._has_table:
            return None
        row = self._conn.execute(
            f"SELECT id, {_COLUMNS} FROM job_run WHERE id = ?", (run_id,)
        ).fetchone()
        return _row_to_run(row) if row is not None else None

    def recent(self, *, limit: int = 30, kind: str = "") -> list[JobRun]:
        if not self._has_table:
            return []
        sql = f"SELECT id, {_COLUMNS} FROM job_run"
        params: list[object] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ?"
        params.append(limit)
        return [_row_to_run(row) for row in self._conn.execute(sql, params)]


def _row_to_run(row: sqlite3.Row) -> JobRun:
    return JobRun(
        id=int(row["id"]),
        kind=row["kind"],
        started_at=load_time(row["started_at"]),
        finished_at=load_time(row["finished_at"]),
        error=row["error"],
        detail=_loads(row["detail_json"]),
    )


__all__ = ["SqliteJobRunLog"]
