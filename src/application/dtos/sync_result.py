# src/application/dtos/sync_result.py
"""同步用例的返回值 —— 只读数据，供 CLI / 定时任务打印与判断成败。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from src.domain.entities.chat_session import ChatSession


@dataclass(frozen=True)
class SessionSyncResult:
    """单个会话的同步结果。"""

    session_id: str
    display_name: str
    is_group: bool
    fetched: int                      # 本次从 wechat-cli 拉到多少条
    saved: int                        # 去重后真正落库多少条
    since: datetime | None = None     # 增量起点（None 表示按最近 N 条全量拉）
    failures: tuple[str, ...] = ()
    unparsed: tuple[str, ...] = ()
    # 发了几次请求。现在恒为 0 或 1（一次大 limit 拿完，不翻页）—— 留着是为了
    # 万一将来又有分页，能一眼看出"是不是又开始翻页了"。
    requests: int = 1
    # 要多少给多少 = 可能还有更多没要到。漏了必须说出来，不能悄悄算了。
    truncated: bool = False
    # 非联系人会话被挡掉的原因。这不是失败，是"故意没做"，所以不进 warnings、
    # 也不影响 ok —— 否则每轮同步都会因为公众号而报"不 ok"。
    skipped_reason: str | None = None
    # 回填（往过去补）专用：目标多少条、补完本地一共多少条、有没有挖到历史尽头。
    backfill_target: int = 0          # 0 = 这次不是回填
    local_total: int = 0
    exhausted: bool = False           # 历史被挖光了，补不到目标也正常

    @property
    def skipped(self) -> bool:
        return self.skipped_reason is not None

    @property
    def is_backfill(self) -> bool:
        return self.backfill_target > 0

    @property
    def backfill_shortfall(self) -> int:
        """还差多少条没补到（不是回填、或已经补够了，都是 0）。"""
        if not self.is_backfill:
            return 0
        return max(0, self.backfill_target - self.local_total)

    def with_backfill(self, target: int) -> SessionSyncResult:
        """把这次拉取贴上"回填"的解读 —— 拉的动作一样，只是目的不同。"""
        return replace(
            self,
            backfill_target=target,
            exhausted=self.fetched < target,
            truncated=False,          # 回填要的就是"最新 target 条"，不是被截断
        )

    @property
    def warnings(self) -> tuple[str, ...]:
        out = list(self.failures) + [
            f'无法解析: {line[:80]}' for line in self.unparsed
        ]
        if self.truncated:
            out.append(
                "要的条数一次给满了，可能还有更早的没拿到 —— 把 --messages 调大"
            )
        return tuple(out)


@dataclass(frozen=True)
class SessionListResult:
    """会话列表的拉取结果：sessions 里**只有联系人**。"""

    sessions: tuple[ChatSession, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()   # (会话名, 挡掉的原因)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)


@dataclass(frozen=True)
class SyncResult:
    """整轮同步的结果。"""

    sessions: tuple[SessionSyncResult, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()   # 非联系人会话，压根没拉

    @property
    def sessions_synced(self) -> int:
        return len(self.sessions)

    @property
    def messages_fetched(self) -> int:
        return sum(s.fetched for s in self.sessions)

    @property
    def messages_saved(self) -> int:
        return sum(s.saved for s in self.sessions)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def warnings(self) -> tuple[str, ...]:
        out: list[str] = []
        for item in self.sessions:
            out.extend(f'[{item.display_name}] {w}' for w in item.warnings)
        return tuple(out)

    @property
    def ok(self) -> bool:
        return not self.warnings
