# src/application/use_cases/dashboard.py
"""后台管理要问的那几个问题 —— 只读，一个模型都不调。

问的是：钱花在哪了（每次调用一行）、某个人我是什么印象、那印象是怎么一层层
长出来的（片段 → 事实 → 画像版本）、以及**每一轮任务到底干了什么**。四样东西
本来就存在库里，这个用例只是把它们**按同一个时间轴**摆出来，不产生新结论。

它刻意不写任何东西：连的库是只读的（见 `readonly=True`）。正在跑任务时也可以
放心开着页面看 —— 页面读不坏库。
"""

from __future__ import annotations

from datetime import datetime

from src.application.dtos.dashboard import (
    DEFAULT_RUNS,
    RUN_CALLS,
    CallFilters,
    ChainStep,
    ContactPage,
    LogPage,
    RunListPage,
    RunPage,
)
from src.application.ports.job_run_log import JobRunLog
from src.application.ports.llm_call_log import CallRecord, LlmCallLog
from src.domain.entities.fact import Fact
from src.domain.entities.user_profile import UserProfile
from src.domain.repositories.profile_repo import EpisodeRun, ProfileRepository, ProfileVersionRef
from src.domain.services.profile_diff import diff_profiles

DEFAULT_DAYS = 14          # 首页柱状图默认看多少天
CONTACT_CALLS = 100        # 联系人页最多列几条该联系人的调用


def _ts(value: datetime | None) -> float:
    """时间排序用的数。没有时间的排到最后（`-inf` 配倒序 = 沉底）。"""
    return value.timestamp() if value else float("-inf")


class DashboardUseCase:
    def __init__(
        self, *, calls: LlmCallLog, profiles: ProfileRepository, runs: JobRunLog
    ) -> None:
        self._calls = calls
        self._profiles = profiles
        self._runs = runs

    # ---- 日志流 ----

    def log_page(self, filters: CallFilters | None = None, *, days: int = DEFAULT_DAYS) -> LogPage:
        filters = filters or CallFilters()
        since = filters.since()
        return LogPage(
            filters=filters,
            rows=tuple(self._calls.recent(
                limit=filters.limit, offset=filters.offset,
                purpose_prefix=filters.purpose_prefix, contact=filters.contact,
                since=since, only_failed=filters.only_failed,
            )),
            # 总数跟这一页用**同一套筛选**（不然翻页翻到最后一页会翻出空页，
            # 因为"共 N 条"数的是没筛过的那些）
            total=self._calls.count(
                since=since, purpose_prefix=filters.purpose_prefix,
                contact=filters.contact, only_failed=filters.only_failed,
            ),
            overall_total=self._calls.count(),
            stats=tuple(self._calls.summary(
                since=since, purpose_prefix=filters.purpose_prefix,
                contact=filters.contact, only_failed=filters.only_failed,
            )),
            days=tuple(self._calls.by_day(
                days=days,
                purpose_prefix=filters.purpose_prefix,
                contact=filters.contact,
                only_failed=filters.only_failed,
            )),
            # 下拉框的选项取**库里出现过的**用途，不是写死一份：写死的话，
            # 改了 purpose 的写法（比如以后把 compose 拆成两档）下拉里就选不到。
            purposes=tuple(sorted({
                stat.purpose.split(":")[0] for stat in self._calls.summary() if stat.purpose
            })),
            has_log=self._calls.available(),
        )

    # ---- 一轮任务 ----

    def runs(self, *, limit: int = DEFAULT_RUNS) -> RunListPage:
        """最近几轮，从新到旧。

        **不给"共 N 轮"**：翻页要的是"一共多少条"（见日志流），任务流水这里
        只列最近几轮就够用。页头那两个数（没跑完的 / 炸了的）也只算**这几轮**，
        不是全库 —— 所以页面上它们跟"最近 N 轮"是绑在一起说的，别读成
        "库里一共就这么多"。
        """
        return RunListPage(
            rows=tuple(self._runs.recent(limit=limit)),
            has_runs=self._runs.available(),
        )

    def run_page(self, run_id: int, *, calls_limit: int = RUN_CALLS) -> RunPage | None:
        """一轮任务 + 它时间窗里的调用。没有这一轮就返回 None。

        归账靠的是**时间窗 [开始, 结尾]**（`job_run` 那两列）：调用账里没有 run_id
        （一轮任务的大半步骤压根不调模型 —— 为了那些步骤给每次调用加一列不值当）。
        只给 `since` 就会把下一轮算进来，所以两头都要。
        """
        run = self._runs.get(run_id)
        if run is None:
            return None
        if run.started_at is None or run.finished_at is None:
            # 少一头就划不出窗：没跑到结尾是缺上界，"这段时间"成了"从现在往回看"；
            # 起头读不出来是缺下界，会一路往回盖住这一轮之前的所有调用（那行时间戳
            # 在库里坏掉才会这样）。两份都是假账，看着却像真的。宁可不列。
            return RunPage(run=run)
        since, until = run.started_at, run.finished_at
        return RunPage(
            run=run,
            calls=tuple(self._calls.recent(since=since, until=until, limit=calls_limit)),
            stats=tuple(self._calls.summary(since=since, until=until)),
            total_calls=self._calls.count(since=since, until=until),
        )

    # ---- 联系人 ----

    def contacts(self, *, limit: int = 50):
        return tuple(self._profiles.list_contact_profiles(limit=limit))

    def contact_page(
        self, session_id: str, *, version: int | None = None, calls_limit: int = CONTACT_CALLS
    ) -> ContactPage | None:
        latest = self._profiles.get_contact_profile(session_id)
        if latest is None:
            return None
        shown = latest if version is None else (
            self._profiles.get_contact_profile_version(session_id, version)
        )
        if shown is None:
            return None

        versions = tuple(self._profiles.list_contact_profile_versions(session_id))
        previous = (
            self._profiles.get_contact_profile_version(session_id, shown.version - 1)
            if shown.version > 1 else None
        )
        # 这一版吃了哪些事实：**两次渲染之间抽出来的**。
        # 事实的抽取时间和画像的更新时间都在库里，这个窗口是唯一能对上两者的口径 ——
        # 画像 payload 里只有事实的**条数**，没有"是哪几条"，所以只能这么划。
        facts = self._profiles.list_facts(session_id, newest_first=False)
        new_facts = _facts_between(facts, previous, shown)
        pending = (
            tuple(f for f in facts if _after(f.extracted_at, shown.updated_at))
            if shown.version == latest.version else ()
        )
        calls = tuple(self._calls.recent(contact=shown.display_name, limit=calls_limit))
        episodes = tuple(self._profiles.list_analyzed_episodes(session_id))

        return ContactPage(
            profile=shown,
            latest=latest,
            previous=previous,
            # 没有上一版就不给 diff（不给一份"全都是新增"的东西充数 ——
            # 页面上那句"这是第 1 版，没有上一版可比"才是实情）
            diff=diff_profiles(previous, shown) if previous is not None else (),
            new_facts=new_facts,
            pending_facts=pending,
            versions=versions,
            episodes=episodes,
            calls=calls,
            # **这个人的调用总数**（跟上面 `calls` 同一个口径）。以前是
            # `self._calls.count()` —— 全库总数，字段名和值不是一回事（2026-11-02 修）
            total_calls=self._calls.count(contact=shown.display_name),
        )

    def chain(self, page: ContactPage) -> tuple[ChainStep, ...]:
        """把片段分析、画像渲染、模型调用摆到一条时间线上（新的在前）。

        **新在前**是跟日志流一致的：打开页面第一眼要看到"刚刚发生了什么"。
        """
        steps: list[ChainStep] = []
        for run in page.episodes:
            steps.append(_episode_step(run))
        for item in page.versions:
            steps.append(_version_step(item, item.evidence_facts))
        for call in page.calls:
            steps.append(_call_step(call))
        steps.sort(key=lambda step: _ts(step.at), reverse=True)
        return tuple(steps)

    # ---- 我的画像 ----

    def me(self) -> UserProfile | None:
        """我自己的默认画像（最新那一版）。一次都没跑过就是 None。

        **没有版本列表**：端口只给了"当前那一版"（`user_profile_version` 那张表
        还没开读的口子）。页面就如实说"这是当前这一版"，别摆一个只有一行的
        版本选择器装作能翻历史。
        """
        return self._profiles.get_user_profile()

    # ---- 会话/消息 ----


def _facts_between(facts, previous, shown) -> tuple[Fact, ...]:
    """`shown` 这一版新吃进去的事实：上一版更新之后、这一版更新之前抽出来的。"""
    lower = previous.updated_at if previous is not None else None
    picked = []
    for fact in facts:
        if lower is not None and not _after(fact.extracted_at, lower):
            continue
        if shown.updated_at is not None and _after(fact.extracted_at, shown.updated_at):
            continue
        picked.append(fact)
    return tuple(picked)


def _after(value: datetime | None, edge: datetime | None) -> bool:
    return bool(value and edge and value > edge)


def _episode_step(run: EpisodeRun) -> ChainStep:
    span = ""
    if run.first_at and run.last_at:
        span = f"（{run.first_at:%m-%d %H:%M} ~ {run.last_at:%m-%d %H:%M}）"
    return ChainStep(
        at=run.analyzed_at,
        kind="分析片段",
        title=f"分析了 {run.message_count} 条消息的片段{span}",
        detail=f"抽出 {run.fact_count} 条事实 · {run.model or '未知模型'}",
        # 一个片段一条事实都没抽出来是**正常结果**（那段就是没营养的寒暄），
        # 不是失败 —— 所以是灰点不是红点。
        tone="done" if run.fact_count else "idle",
    )


def _version_step(item: ProfileVersionRef, facts: int) -> ChainStep:
    return ChainStep(
        at=item.updated_at,
        kind="渲染画像",
        title=f"渲染出第 {item.version} 版画像",
        detail=f"这一版踩在 {facts} 条事实上",
        tone="info",
    )


def _call_step(call: CallRecord) -> ChainStep:
    detail = (
        f"{call.total_tokens} token（未命中 {call.cache_miss_tokens}） · {call.elapsed_ms} ms"
        f" · {call.model}"
    )
    return ChainStep(
        at=call.at,
        kind="调用",
        title=call.purpose or "llm",
        detail=f"{detail}｜{call.error}" if call.error else detail,
        tone="done" if call.ok else "error",
    )
