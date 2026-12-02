# src/application/use_cases/travel_plan.py
"""旅游链第二段：**排一次行程** —— brief → 地图工具循环 → 校验 →（必要时）改一次。

    brief    P3 那一套：旧事 + 原话 + 你的那句话 → 可能想去哪、在意什么   —— 一次调用
    plan     模型带地图工具排行程（每个地名、每段路、营业时间都从地图来） —— 几轮调用
    check    确定性校验：天数/排太满/关门/折返/预算，对着地图那本账 —— 不花钱
    repair   有问题就改一次（只改被点到的地方），再校验一次        —— 最多一次

**为什么先要 brief 再排行程**：不读偏好就排，"她怕累"“预算两千”这些全丢，排出来的
是通用攻略。brief 读不出东西（没聊过旅游）就**不硬排** —— 那会把"没依据"包装成
"我替你安排好了"。

**出发地和目的地**：`destination` 没给就从 brief 里挑一个**说了想要的**（`want`），
挑不出来就不排（返回 `blocked_reason`）。**绝不拿 `avoid` 的去排** —— "别去太冷的"
被排成"哈尔滨三日游"是最坏的一种错。

**修复只有一次**（plan §6.3）：改完还不如原来，就把原来那版留下并说明 —— 不无限反思、
也别把改坏的版本交给用户。**两次校验的结果都留在结果里**，"改了一轮没改好"是要看见的事。
"""

from __future__ import annotations

import time
from datetime import datetime

from src.application.dtos.map_result import MapLedger
from src.application.dtos.progress import MCP, TOOL, VALIDATED, ProgressEvent
from src.application.dtos.travel_plan_result import TravelPlanResult
from src.application.dtos.travel_result import (
    KNOWN,
    WANT,
    TravelBrief,
    TravelEvidenceSet,
)
from src.application.ports.map_provider import MapProvider
from src.application.ports.progress import ProgressSink
from src.application.ports.travel_planner import TravelPlanner
from src.application.use_cases.travel_map_tools import MapToolkit
from src.application.use_cases.travel_preference import TravelPreferenceUseCase
from src.application.use_cases.travel_validation import ValidationReport, validate_plan

class TravelPlanUseCase:
    """构造全 keyword-only，跟别的用例一个写法。"""

    def __init__(
        self,
        *,
        preference: TravelPreferenceUseCase,
        planner: TravelPlanner,
        provider: MapProvider,
        progress: ProgressSink | None = None,
    ) -> None:
        self._preference = preference
        self._planner = planner
        self._provider = provider
        self._progress = progress

    def plan(
        self,
        name: str,
        *,
        session_id: str | None = None,
        request: str = "",
        context: str = "",
        budget_text: str = "",
        days: int = 0,
        origin: str = "",
        destination: str = "",
        now: datetime | None = None,
        progress: ProgressSink | None = None,
        with_history: bool = True,
    ) -> TravelPlanResult:
        """`progress` 是这一轮的出口（入口那边每个会话一个，不给就用构造时那个）。

        `request` 是**用户这一句原话**（这一趟要改什么）；`context` 是**这一趟之前
        已经说过什么**（槽位 + 上一版行程 + 最近几轮）。两者分开是有意的：
        `request` 还会被拿去校验预算、拼 brief 的「你发的那句」—— 把上一版行程混进去，
        校验会按旧预算审（2026-10-27 真跑 #124：`2 天、预算2000` 被读成 2 块）。

        `budget_text` 是合并后的预算槽位：这轮只说「三天」时，`request` 里没有预算，
        但这一趟的预算还在。

        `with_history=False`：**不翻他们过去的聊天**，只按 `request` + `destination` 排。
        2026-10-24 你要的那条"解耦"：查不查历史由上层（主 Agent）按用户的话决定 ——
        "别翻旧账 / 就按我说的来"就不查，省掉 5 次嵌入 + 1 次归纳，也不用等那 3 秒。
        **代价**：不查历史就没有"想去哪"的候选，所以必须明说目的地。
        """
        sink = progress if progress is not None else self._progress
        started = time.monotonic()
        if with_history:
            brief = self._preference.brief(
                name, session_id=session_id, request=request, now=now
            )
        else:
            brief = _blank_brief(name, session_id=session_id, request=request)
        warnings: list[str] = list(brief.warnings)
        if not with_history:
            warnings.append("没翻他们过去的聊天（按你说的/按主助手判断）")

        blocked = _blocked_reason(brief, destination)
        if blocked and not with_history and not destination.strip():
            blocked = "不看历史就得明说去哪 —— 给我一个目的地（城市或地方）"
        if blocked:
            return TravelPlanResult(
                brief=brief,
                blocked_reason=blocked,
                warnings=tuple(warnings),
                map_provider=self._provider.name,
                elapsed_ms=_ms(started),
            )

        if not destination:
            destination = _pick_destination(brief) or ""
            warnings.append(f"目的地是从材料里挑的（{destination}）—— 想换就明说要去哪")

        # 目的地当"这座城市"的提示：高德认地名会认到别的省（「灵隐寺」→ 重庆），
        # 给个提示就基本不会了；提示不对会自己回退（见 `MapToolkit`）。
        toolkit = MapToolkit(self._provider, city_hint=destination)
        self._emit(TOOL, f"开始排{_days_text(days)}的行程（可以调地图）", started, sink)

        draft = self._planner.plan(
            brief=brief, request=request, context=context, days=days, origin=origin,
            destination=destination, tools=toolkit.tools(), now=now,
        )
        warnings += list(draft.warnings)
        self._emit(MCP, _map_text(toolkit.ledger), started, sink)

        wants = days if days > 0 else 0
        report = validate_plan(
            draft.plan, ledger=toolkit.ledger, request=request,
            budget_text=budget_text,
            want_days=wants, today=(now or datetime.now()).date(),
        )
        self._emit(VALIDATED, _report_text(report), started, sink)

        plan = draft.plan
        repaired: ValidationReport | None = None
        kept = False
        if report.high and not draft.failed:
            fixed = self._planner.repair(
                plan=draft.plan, issues=report.to_prompt(), request=request,
                context=context, tools=toolkit.tools(), now=now,
            )
            warnings += list(fixed.warnings)
            if not fixed.failed:
                # **两次校验都留着**：改完不如原版就把原版留下（改了没改好也得看得见）
                repaired = validate_plan(
                    fixed.plan, ledger=toolkit.ledger, request=request,
                    budget_text=budget_text,
                    want_days=wants, today=(now or datetime.now()).date(),
                )
                # **"改好了"不能只看 high 的条数**（2026-11-01 修）：一份 0 天的空行程
                # 只有 `empty_plan` 一条 high，而能用的原版可能挂着两条 —— 按条数算，
                # 空行程"变好了"，用户拿到的是一份什么都没排的行程。
                # 现在要求：① 新版真的能看（有天数、有点）；② high 确实少了。
                kept = fixed.plan.ok and len(repaired.high) < len(report.high)
                if kept:
                    plan = fixed.plan
                    warnings.append("按校验问题改过一版（那一版还在，见 repaired）")
                else:
                    how = (
                        f"问题 {len(report.high)} → {len(repaired.high)}"
                        if fixed.plan.ok else "改出来的那版一天都没排"
                    )
                    warnings.append(f"改过一版但没变好（{how}），保留了原来那版")
                self._emit(
                    VALIDATED,
                    f"改完再校验：{_issue_count(repaired)}"
                    + ("，留用新版" if kept else "，没比原来好，保留原版"),
                    started,
                    sink,
                )

        return TravelPlanResult(
            brief=brief,
            plan=plan,
            report=report,
            repaired=repaired,
            repair_kept=kept,
            ledger=toolkit.ledger,
            map_provider=self._provider.name,
            model=draft.model or self._planner.model,
            elapsed_ms=_ms(started),
            failed=draft.failed,
            warnings=tuple(warnings),
        )

    def _emit(
        self, stage: str, text: str, started: float, sink: ProgressSink | None
    ) -> None:
        if sink is None:
            return
        sink.emit(
            ProgressEvent(stage=stage, text=text, at=datetime.now(), elapsed_ms=_ms(started))
        )


# ---------------------------------------------------------------- 小工具


def _blank_brief(name: str, *, session_id: str | None, request: str) -> TravelBrief:
    """`with_history=False` 时用的空材料：**保留"问的是谁、要求是什么"**，证据为空。

    这样排行程那一步的 prompt 还是同一份（材料一段空着就行），不用为"不查历史"
    另写一套 prompt。
    """
    return TravelBrief(
        evidence=TravelEvidenceSet(
            asked_for=name,
            contact=name,
            session_id=session_id or "",
            known=True,
            request=request,
            items=(),
        )
    )


def _blocked_reason(brief: TravelBrief, destination: str) -> str:
    """这一轮压根排不了的原因。**排不了就说排不了**，别硬凑一份行程出来。"""
    evidence = brief.evidence
    if evidence.blocked_reason:
        return evidence.blocked_reason
    if evidence.needs_clarification:
        return f"名字对上了不止一个会话：{ '、'.join(evidence.candidates) } —— 用更完整的名字再来"
    if brief.failed:
        return "偏好那一步没读成（模型挂了），先把 brief 跑通再排行程"
    if destination:
        return ""
    if _pick_destination(brief):
        return ""
    return (
        "材料里挑不出一个「想去」的目的地 —— 先说清去哪（或先跑一次 "
        "`travel_cli brief` 看材料捞到了什么）"
    )


def _pick_destination(brief: TravelBrief) -> str | None:
    """从 brief 里挑一个能拿去排的：**只挑 `want`**，先挑明说过的。"""
    wanted = [item for item in brief.destinations if item.polarity == WANT]
    if not wanted:
        return None
    known = [item for item in wanted if item.confidence == KNOWN]
    return (known or wanted)[0].name


def _days_text(days: int) -> str:
    return f"{days} 天" if days > 0 else "这次"


def _map_text(ledger: MapLedger) -> str:
    if not ledger.calls:
        return "这一轮一次地图都没调"
    parts = "、".join(f"{name} {count} 次" for name, count in ledger.calls.items())
    tail = f"（{len(ledger.errors)} 次没查成）" if ledger.errors else ""
    return f"地图查了 {sum(ledger.calls.values())} 次：{parts}{tail}"


def _report_text(report: ValidationReport) -> str:
    if report.ok:
        return f"校验过了（{_checks_text(report)}）"
    return f"校验挑了 {_issue_count(report)} —— 要改"


def _issue_count(report: ValidationReport) -> str:
    return f"{len(report.high)} 条要改、{len(report.issues) - len(report.high)} 条提示"


def _checks_text(report: ValidationReport) -> str:
    checks = report.checks
    bits = [f"{checks.get('days', 0)} 天", f"{checks.get('stops', 0)} 个点"]
    if checks.get("legs_checked"):
        bits.append(f"核了 {checks['legs_checked']} 段路")
    if checks.get("open_times"):
        bits.append(f"核了 {checks['open_times']} 处营业时间")
    return "、".join(bits)


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = ["TravelPlanUseCase"]
