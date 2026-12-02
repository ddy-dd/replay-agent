# src/interfaces/stacks/dashboard.py
"""后台管理的组合根 —— 跟别的栈文件一样，这里是唯一 new 具体实现的地方。

**全都是只读连接**：库里存着聊天原文，一个"看不坏东西"的页面才敢在任务跑着的
时候开着。所以这里连不上库就直接报错让人知道，不偷偷建一个空库出来 ——
建出来只会看到一页"什么都没有"，然后以为是数据没同步。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from src.application.use_cases.dashboard import DashboardUseCase
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository


class DashboardUnavailable(RuntimeError):
    """库打不开（多半是还没跑过任务）。消息里带上该做什么。"""


@dataclass
class DashboardStack:
    config: AppConfig
    db_path: Path
    profiles: SqliteProfileRepository
    calls: SqliteCallLog
    runs: SqliteJobRunLog
    use_case: DashboardUseCase

    def close(self) -> None:
        self.profiles.close()
        self.calls.close()
        self.runs.close()

    def __enter__(self) -> "DashboardStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def _require_tables(db: Path) -> None:
    """画像那几张表在不在。

    只打开不建表（`mode=ro`），所以库要是只同步过消息、从没刷新过画像，
    查询会抛一句 "no such table" —— 让人对着这句话猜半天。这里先问清楚，
    缺什么、该跑什么，一次说完。

    **`job_run` 不在这一张名单里**：它跟画像表不是一回事 —— 它是流水，一次都没
    跑过就没有。检查了这一张的话，一个"头像刚建好、还没跑过任务"的库会因为少一张
    流水表而整个打不开，而缺的其实只是那一页。缺着的那一页自己会如实说
    （见 `RunListPage.has_runs`）。
    """
    needed = (
        "contact_profile", "contact_profile_version",
        "profile_fact", "profile_episode",
        # 「我的画像」那页读这两张。少了它们，别的页都正常、只有那一页 500
        # （no such table），看着像那一页自己的 bug。
        "user_profile", "user_profile_version",
    )
    # 开完要**自己关**：`with sqlite3.connect(...)` 只管提交/回滚，不关连接
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    except sqlite3.DatabaseError as e:
        # 文件在、但它不是个 sqlite 库（或者已经坏了）。原样带上 sqlite3 那句话 ——
        # 让人看到的是"该怎么办"，而不是一行 traceback。
        raise DashboardUnavailable(
            f"这个库打不开：{db}\n"
            f"sqlite3 说：{e}\n"
            f"（不是 sqlite 数据库，或者文件坏了。用 --db 指一个真的库试试）"
        ) from e
    finally:
        conn.close()
    missing = [name for name in needed if (name,) not in rows]
    if missing:
        raise DashboardUnavailable(
            f"这个库里还没有画像的表：{'、'.join(missing)}。\n"
            f"说明画像那条线还没跑过。跑一轮就有了：\n"
            f"  python -m src.main\n"
            f"（页面是只读的，不会自己建表）"
        )


def build_dashboard(db_path: str | Path | None = None, *, config_path: str | Path | None = None) -> DashboardStack:
    config = load_config(config_path)
    db = Path(db_path or config.db_path)
    if not db.exists():
        raise DashboardUnavailable(
            f"找不到库：{db}\n"
            f"先跑一轮任务把数据攒出来 —— 比如：\n"
            f"  .venv/bin/python -m src.main --no-sync --no-index\n"
            f"（这个页面是只读的：不会替你建库，也不会写任何东西）"
        )
    _require_tables(db)
    profiles = SqliteProfileRepository(db, readonly=True)
    calls = SqliteCallLog(db, readonly=True)
    # 只读打开的 job_run 在表还没建起来时也开得成（`available()` 回答 false）——
    # 跟画像表不一样，没人指望它一定在。见 _require_tables 的说明。
    runs = SqliteJobRunLog(db, readonly=True)
    return DashboardStack(
        config=config,
        db_path=db,
        profiles=profiles,
        calls=calls,
        runs=runs,
        use_case=DashboardUseCase(calls=calls, profiles=profiles, runs=runs),
    )
