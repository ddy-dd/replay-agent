# src/application/dtos/dashboard.py
"""后台管理要的那几页数据结构 —— 只装数据，排版全在 views 里。

这一层的口径（写下来是因为页面上必须原样说给人听）：

- **筛选是可回看的**：`CallFilters` 自带"人话描述"，页头就显示它。翻到第三页
  的人得看得出"我看的是筛过的"，否则会把筛出来的数字当成全部。
- **`ChainStep` 是三种记录按时间摆在一起**：分析片段、渲染画像、模型调用。
  事实和画像版本都是从片段里长出来的，分开看永远说不清"这一版为什么变成这样"。
- **`RunPage` 靠时间窗把调用归到某一轮**：调用账里没有 run_id（见
  `job_run_log.py` 的说明），"这一轮花了多少"是用 `job_run` 那两列圈出来的。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from src.application.ports.job_run_log import JobRun
from src.application.ports.llm_call_log import CallRecord, CallStat
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.fact import Fact
from src.domain.repositories.profile_repo import EpisodeRun, ProfileVersionRef
from src.domain.services.profile_diff import FieldDiff

DEFAULT_LIMIT = 100
DEFAULT_RUNS = 30          # 任务流水那一页默认看多少轮
RUN_CALLS = 200            # 一轮任务最多列几条调用


@dataclass(frozen=True)
class CallFilters:
    """日志流的筛选条件。空着就是"什么都看"。"""

    purpose_prefix: str = ""     # extract / compose / reply / judge
    contact: str = ""            # 归到某个人名下的（见 CallRecord.contact）
    only_failed: bool = False
    days: int = 0                # 只看最近几天；0 = 不限
    limit: int = DEFAULT_LIMIT
    offset: int = 0

    def since(self, now: datetime | None = None) -> datetime | None:
        if self.days <= 0:
            return None
        # 从今天 0 点往前推 days-1 天 —— "最近 3 天"是含今天的三天，
        # 不是"72 小时前"，不然同一个页面上"今天"和"最近 3 天"会对不上。
        today = (now or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)
        return today - timedelta(days=self.days - 1)

    @property
    def filtered(self) -> bool:
        return bool(self.purpose_prefix or self.contact or self.only_failed or self.days)

    def describe(self) -> str:
        if not self.filtered:
            return "全部调用"
        parts = []
        if self.purpose_prefix:
            parts.append(f"用途 {self.purpose_prefix}:*")
        if self.contact:
            parts.append(f"联系人「{self.contact}」")
        if self.only_failed:
            parts.append("只看失败的")
        if self.days:
            parts.append(f"最近 {self.days} 天")
        return " ・ ".join(parts)

    def at(self, *, offset: int) -> "CallFilters":
        return CallFilters(
            purpose_prefix=self.purpose_prefix, contact=self.contact,
            only_failed=self.only_failed, days=self.days, limit=self.limit, offset=offset,
        )

    def query(self, **changes: object) -> str:
        """拼成链接上的查询串（翻页、'去掉某条筛选'都用它）。"""
        values = {
            "purpose": self.purpose_prefix, "contact": self.contact,
            "failed": "1" if self.only_failed else "", "days": str(self.days or ""),
            "offset": str(self.offset), **changes,
        }
        pairs = [f"{key}={value}" for key, value in values.items() if str(value) not in ("", "0")]
        return "&".join(pairs)


@dataclass(frozen=True)
class LogPage:
    """日志流首页：筛出来的那一页 + 这一页之上的账。"""

    filters: CallFilters
    rows: tuple[CallRecord, ...] = ()
    total: int = 0                             # **当前筛选下**一共多少条
    overall_total: int = 0                     # 库里一共多少条（用来提示"你只看了其中一部分"）
    stats: tuple[CallStat, ...] = ()           # 当前筛选下按用途汇总
    days: tuple[tuple[str, int, int], ...] = ()  # (哪天, 次数, token)，含没调用的那几天
    purposes: tuple[str, ...] = ()             # 库里有过的用途前缀（筛选下拉的选项）
    has_log: bool = True                       # 库里到底有没有这张流水账（见端口里的 available）

    @property
    def tokens(self) -> int:
        return sum(row.total_tokens for row in self.rows)

    @property
    def failed(self) -> int:
        return sum(1 for row in self.rows if not row.ok)

    @property
    def has_more(self) -> bool:
        return self.filters.offset + len(self.rows) < self.total

    @property
    def has_previous(self) -> bool:
        return self.filters.offset > 0

    @property
    def page_label(self) -> str:
        if self.total == 0:
            return "0 条"
        if not self.rows:
            # offset 翻过头了（手改 URL、或者边翻边有新调用进来）：别拼出
            # 「第 101–100 条」这种区间（2026-11-02 修）
            return f"这一页没有记录（共 {self.total} 条，翻过头了）"
        first = self.filters.offset + 1
        return f"第 {first}–{first + len(self.rows) - 1} 条，共 {self.total} 条"


@dataclass(frozen=True)
class ChainStep:
    """分析链路上的一步。三种记录（片段/画像版本/调用）共用这一个形状。"""

    at: datetime | None
    kind: str            # 分析片段 / 渲染画像 / 调用
    title: str
    detail: str = ""
    tone: str = "done"   # done / info / warning / error / idle（决定那个小圆点的颜色）


@dataclass(frozen=True)
class ContactPage:
    """联系人页：当前（或指定的历史）版本 + 跟上一版的差异 + 分析链路。"""

    profile: ContactProfile                      # 正在看的这一版
    latest: ContactProfile | None = None         # 最新一版（看的若是历史版，页头要提示）
    previous: ContactProfile | None = None       # 用来比的那一版
    diff: tuple[FieldDiff, ...] = ()
    new_facts: tuple[Fact, ...] = ()             # 这一版窗口里新抽出来的事实
    pending_facts: tuple[Fact, ...] = ()         # 已抽取、但还没进任何一版画像的
    versions: tuple[ProfileVersionRef, ...] = ()
    episodes: tuple[EpisodeRun, ...] = ()
    calls: tuple[CallRecord, ...] = ()
    total_calls: int = 0

    @property
    def is_latest(self) -> bool:
        return self.latest is None or self.profile.version == self.latest.version


@dataclass(frozen=True)
class RunListPage:
    """任务流水那一页：最近几轮 + 这张表到底在不在。"""

    rows: tuple[JobRun, ...] = ()
    has_runs: bool = True        # 库里到底有没有这张表（见端口里的 available）

    @property
    def unfinished(self) -> int:
        """**这一页列出来的**这几轮里有几轮没跑到结尾 —— 它是最该被看见的一种失败，
        什么都不留的话它跟"这一轮压根没跑"看着一模一样，所以页头直接挂出来。

        **别把它读成全库统计**：只算了这几行。攒够 `limit` 轮更晚的任务之后，
        一轮老早跑到一半就没了的任务照样会滚出这一页（它按开始时间从新到旧排），
        那时候这个数就看不见它了。页面上说这个数的时候带着"最近 N 轮"一起说。
        """
        return sum(1 for row in self.rows if not row.finished)

    @property
    def failed(self) -> int:
        """这一页里有几轮**真的炸了**。

        `error` 只记异常（见 ports/job_run_log.py）：群聊、名字撞车这类有意的
        收手写进 detail 的 `blocked_reason` / `candidates`，不写 error ——
        否则这个数会把"这一版就不该往下走"算成故障。
        """
        return sum(1 for row in self.rows if row.finished and row.error)


@dataclass(frozen=True)
class RunPage:
    """一轮任务：它自己那一行 + 那段时间窗里的模型调用。

    `detail`（这一轮自己的报告）留在 `run.detail` 里原样给出去 —— 这个 DTO 不认识
    它的形状，也不该认识：换个入口就是换一份，这里一行不用改。
    """

    run: JobRun
    calls: tuple[CallRecord, ...] = ()
    stats: tuple[CallStat, ...] = ()
    total_calls: int = 0

    @property
    def window_known(self) -> bool:
        """这一轮有没有能划出来的时间窗（见 use case）。

        **两头都在才算划得出来**：没有结尾就没有上界，划出来的是"从现在往回看"；
        起头读不出来（那行时间戳在库里坏了）就只剩上界，会一路往回把这一轮之前
        所有调用都算成它的 —— 两种都是假账，看着却像真的。

        这时候 `calls` 是空的，而**空着的意思必须是"数不清"，不是"一次都没调"** ——
        页面照着这个标记说话。
        """
        return self.run.started_at is not None and self.run.finished_at is not None
