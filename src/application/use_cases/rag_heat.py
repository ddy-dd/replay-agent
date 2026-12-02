# src/application/use_cases/rag_heat.py
"""判断每个联系人的 RAG 生命周期状态 —— 谁该进、谁该缩、谁永久留着。

**默认是 dry run**：只报告，不改任何状态，更不碰索引。要真的推进状态得显式
`apply=True`。理由跟画像那边一样 —— 这类"自动清数据"的动作，第一次上线
就该先跑一段时间看它想干什么，而不是直接让它动手。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from src.application.dtos.rag_result import RagStatusResult, RagStatusRow
from src.application.ports.heat_probe import HeatProbe
from src.application.ports.rag_registry import RagRegistry
from src.domain.entities.contact_heat import MONTH, WEEK, build_series
from src.domain.repositories.message_repo import MessageRepository
from src.domain.services.analysis_scope import analysis_scope
from src.domain.services.rag_lifecycle import (
    DEFAULT_SCALE,
    HeatScale,
    HeatSnapshot,
    RagState,
    decide,
)
from src.domain.services.session_scope import is_contact_session

WEEKLY_PERIODS = 8          # 展示/判定用最近 8 周（判定最多要 4）
MONTHLY_PERIODS = 12        # 半年档要 6 个月，取 12 给足余量


class RagHeatUseCase:
    def __init__(
        self,
        *,
        messages: MessageRepository,
        probe: HeatProbe,
        registry: RagRegistry,
        scale: HeatScale = DEFAULT_SCALE,
        weekly_periods: int = WEEKLY_PERIODS,
        monthly_periods: int = MONTHLY_PERIODS,
    ) -> None:
        self._messages = messages
        self._probe = probe
        self._registry = registry
        self._scale = scale
        self._weekly_periods = weekly_periods
        self._monthly_periods = monthly_periods

    # ---- 主流程 ----

    def status(
        self,
        *,
        names: Sequence[str] = (),
        session_limit: int = 50,
        today: date | None = None,
        apply: bool = False,
    ) -> RagStatusResult:
        today = today or date.today()
        rows: list[RagStatusRow] = []
        errors: list[tuple[str, str]] = []
        notes: list[str] = []

        for session in self._pick(session_limit, names):
            try:
                rows.append(self._snapshot(session, today, apply=apply))
            except Exception as error:                      # noqa: BLE001 - 一个人失败不该拖垮整轮
                errors.append((session.display_name or session.session_id, str(error)))

        notes.append(
            "热度是**直接问 wechat-cli** 量出来的，不是从本地库算的 —— "
            "本地库每条会话只留几百条，对热的人是盲的"
        )
        if not apply:
            notes.append("本轮是 dry run，只报告不动手（要推进状态加 --apply）")
        return RagStatusResult(rows=tuple(rows), scale=self._scale,
                               errors=tuple(errors), notes=tuple(notes))

    # ---- 内部 ----

    def _pick(self, session_limit: int, names: Sequence[str]) -> list:
        wanted = {n.strip() for n in names if n.strip()}
        picked = []
        for session in self._messages.list_sessions(limit=max(session_limit, 200)):
            if not is_contact_session(session):
                continue
            if names and not any(w in session.display_name for w in wanted):
                continue
            if analysis_scope(session).value == "group":
                continue          # 群聊的 RAG 还没设计，别硬塞进一对一这套门槛里
            picked.append(session)
        return picked[:session_limit]

    def _snapshot(self, session, today: date, *, apply: bool) -> RagStatusRow:
        since = self._window_start(today)
        daily = self._probe.measure(session, since=since, until=today)
        weekly = build_series(
            daily, session_id=session.session_id, kind=WEEK,
            until=today, periods=self._weekly_periods,
        )
        monthly = build_series(
            daily, session_id=session.session_id, kind=MONTH,
            until=today, periods=self._monthly_periods,
        )

        state = self._registry.state_of(session.session_id)
        decision = decide(
            session_id=session.session_id, state=state,
            weekly=weekly, monthly=monthly, scale=self._scale,
        )
        if apply and decision.target is not state:
            self._registry.set_state(session.session_id, decision.target)

        snapshot = HeatSnapshot(
            session_id=session.session_id,
            display_name=session.display_name,
            state=state,
            weekly=weekly,
            monthly=monthly,
            decision=decision,
        )
        return RagStatusRow(
            snapshot=snapshot,
            probe_pages=self._pages(session, since, today),
            inspected_days=(today - since).days + 1,
        )

    def _window_start(self, today: date) -> date:
        """探测窗口从**最长的那个判定需求**倒推 —— 半年档要 6 个月，就拉 12 个月。"""
        months = self._monthly_periods - 1
        index = today.year * 12 + (today.month - 1) - months
        return date(index // 12, index % 12 + 1, 1)

    def _pages(self, session, since: date, until: date) -> int:
        getter = getattr(self._probe, "pages_needed", None)
        return getter(session, since=since, until=until) if getter else 0


__all__ = ["RagHeatUseCase", "MONTHLY_PERIODS", "WEEKLY_PERIODS", "RagState"]
