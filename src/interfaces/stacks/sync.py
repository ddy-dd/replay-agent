# src/interfaces/stacks/sync.py
"""定时同步任务 —— 组合根：把 wechat-cli 网关 + SQLite 仓储 + 同步用例装配起来。

日常那一轮**不从这里进**（它走 `src.main` → `stacks/daily.py`：先定名单、再按人拉消息）。
`run_backfill_job` 是另一件事：**往过去补**。首次同步会把水位线钉在最新一条上，
更早的记录不补就永远拿不到（详见 message_sync 的说明）。补多深由热度决定，
所以这个函数要把热度探测也装配上。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from src.application.dtos.sync_result import SyncResult
from src.application.use_cases.message_sync import (
    DEFAULT_SESSION_LIMIT,
    MessageSyncUseCase,
)
from src.domain.entities.contact_heat import WEEK, build_series
from src.domain.services.sync_depth import (
    DEFAULT_DEPTH_WEEKS,
    DepthTarget,
    target_messages,
)
from src.infrastructure.adapters.wechat_cli.heat_probe_impl import WeChatCliHeatProbe
from src.infrastructure.adapters.wechat_cli.wechat_cli_adapter import WeChatCliAdapter
from src.infrastructure.config import DEFAULT_DB_PATH
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository


def build_message_sync(
    db_path: str | Path | None = None,
    account: str | None = None,
    executable: str = "wechat-cli",
    repo: SqliteMessageRepository | None = None,
) -> MessageSyncUseCase:
    """装配一个同步用例；repo 传了就用外部传入的连接（调用方负责 close）。"""
    repository = repo or SqliteMessageRepository(db_path or DEFAULT_DB_PATH)
    gateway = WeChatCliAdapter(executable=executable, account=account)
    return MessageSyncUseCase(gateway=gateway, repo=repository)


@dataclass(frozen=True)
class BackfillPlan:
    """给某个会话定的回填目标 —— 连同依据一起，能打印出来核对。"""

    session_id: str
    display_name: str
    target: DepthTarget
    local_before: int

    @property
    def shortfall(self) -> int:
        return max(0, self.target.messages - self.local_before)


@dataclass(frozen=True)
class BackfillReport:
    """回填结果 + 计划，一起交出去（计划光看结果看不出来）。"""

    result: SyncResult
    plans: tuple[BackfillPlan, ...] = ()

    @property
    def needed(self) -> tuple[BackfillPlan, ...]:
        """真要动手的那些（已经够深的不用跑）。"""
        return tuple(p for p in self.plans if p.shortfall > 0)


def plan_backfill(
    repo: SqliteMessageRepository,
    probe: WeChatCliHeatProbe,
    *,
    weeks: int = DEFAULT_DEPTH_WEEKS,
    session_limit: int = DEFAULT_SESSION_LIMIT,
    today: date | None = None,
) -> tuple[BackfillPlan, ...]:
    """逐个数本地存了多少、热度说该存多少，差多少就是差多少。"""
    now = today or date.today()
    since = now - timedelta(weeks=weeks)
    plans: list[BackfillPlan] = []
    for session in repo.list_sessions(limit=session_limit):
        daily = probe.measure(session, since=since, until=now)
        weekly = build_series(
            daily, session_id=session.session_id, kind=WEEK, until=now, periods=weeks
        )
        plans.append(
            BackfillPlan(
                session_id=session.session_id,
                display_name=session.display_name or session.session_id,
                target=target_messages(weekly, weeks=weeks),
                local_before=repo.count_messages(session.session_id),
            )
        )
    return tuple(plans)


def run_backfill_job(
    db_path: str | Path | None = None,
    account: str | None = None,
    executable: str = "wechat-cli",
    weeks: int = DEFAULT_DEPTH_WEEKS,
    session_limit: int = DEFAULT_SESSION_LIMIT,
    today: date | None = None,
    dry_run: bool = False,
) -> BackfillReport:
    """往过去补到热度说的深度。异常的由调用方（调度器）记录。

    dry_run=True 只算计划和现状，**一条都不拉** —— 先看看要补多少再决定，
    免得一上来就对着十几个会话翻几千页。
    """
    with SqliteMessageRepository(db_path or DEFAULT_DB_PATH) as repo:
        gateway = WeChatCliAdapter(executable=executable, account=account)
        probe = WeChatCliHeatProbe(gateway=gateway)
        plans = plan_backfill(
            repo, probe, weeks=weeks, session_limit=session_limit, today=today
        )
        if dry_run:
            return BackfillReport(result=SyncResult(), plans=plans)
        use_case = MessageSyncUseCase(gateway=gateway, repo=repo)
        result = use_case.backfill_messages(
            {p.session_id: p.target.messages for p in plans},
            sessions=repo.list_sessions(limit=session_limit),
        )
        return BackfillReport(result=result, plans=plans)
