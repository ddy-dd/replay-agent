# src/infrastructure/persistence/sqlite_support.py
"""几个 SQLite 仓储共用的小件 —— **只放真的逐字重复过的**。

现在是 `table_exists`：五个仓储（调用账 / 任务流水 / 地图缓存 / 待答状态 /
子 Agent 缓存）各自抄了一遍同一句 `sqlite_master` 查询，加一个表就要改五处。
表名由调用方给，查询走参数绑定（不拼字符串）。
"""

from __future__ import annotations

import sqlite3


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    """这张表建出来没有。**只认表，不认视图** —— 我们只用表。"""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


__all__ = ["table_exists"]
