# src/application/dtos/travel_plan_result.py
"""一次「排个行程」的产出（P4）。

**跟 `travel_result.py` 分开放**：那一份是"TA 可能想去哪"（材料 + brief），这一份是
"这几天怎么走"（行程 + 校验）。两者的读者不一样 —— brief 是拿来看证据准不准的，
行程是拿去照着走的；摆在一个文件里，字段早晚会被互相借来借去（比如把 evidence
塞进行程里，后台那一页就变成两页的内容）。

**`to_detail()` 里那几块一个都不能少**：偏好（凭什么排的）、行程、校验（挑了什么问题）、
地图账本（这轮真查过什么）。少哪一块，后台都得靠猜 —— 看得见的是行程好看，
看不见的是它编的。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.application.dtos.map_result import MapLedger
from src.application.dtos.travel_result import TravelBrief
from src.application.use_cases.travel_validation import ValidationReport
from src.domain.entities.travel_plan import TravelDay, TravelPlan, TravelStop


@dataclass(frozen=True)
class TravelPlanResult:
    """一次行程的全部产出。`blocked_reason` 非空 = 这一轮压根没排（不用看行程）。"""

    brief: TravelBrief | None = None
    plan: TravelPlan = field(default_factory=TravelPlan)
    report: ValidationReport | None = None
    # 修复那一轮**改完之后**的校验结果。`repair_kept=False` 时这份是"没留用"的那版，
    # 但仍然摆出来 —— "改了一轮没改好"本身就是要看见的事（不然会以为没修过）。
    repaired: ValidationReport | None = None
    repair_kept: bool = False
    ledger: MapLedger | None = None
    map_provider: str = ""
    model: str = ""
    elapsed_ms: int = 0
    failed: bool = False
    blocked_reason: str = ""
    warnings: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.blocked_reason and not self.failed and self.plan.ok

    def to_detail(self) -> dict[str, object]:
        """进 `job_run.detail` 的那一份。

        **先铺材料的，再用计划自己的值盖上去**（2026-11-01 修）：材料那一份
        （`TravelBrief.to_detail()`）也带 `blocked_reason / warnings / failed /
        model / elapsed_ms` 这五个同名键。以前是把材料 update 到计划字段**之上**，
        于是计划级的拦截原因和提醒全被盖成空串 —— 后台看到的是"成功的空行程"，
        `travel_cli plan` 被拦下的那一轮更是连原因都没有。
        现在的顺序反过来；warnings 两边合并，不互相覆盖。
        """
        material = self.brief.to_detail() if self.brief is not None else {"evidence": []}
        material_warnings = [str(w) for w in (material.get("warnings") or ())]
        return {
            **material,
            "map_provider": self.map_provider,
            "plan": plan_detail(self.plan),
            "validation": self.report.to_detail() if self.report else {},
            "repaired": self.repaired.to_detail() if self.repaired else {},
            "repair_kept": self.repair_kept,
            "map": self.ledger.to_detail() if self.ledger else {},
            "model": self.model,
            "elapsed_ms": self.elapsed_ms,
            "failed": self.failed,
            # 计划级拦截优先；计划没拦时才用材料那边的（名字撞车 / 库里没这个人）
            "blocked_reason": self.blocked_reason or str(material.get("blocked_reason") or ""),
            "brief_failed": bool(material.get("failed")),
            "warnings": list(self.warnings) + [
                w for w in material_warnings if w not in self.warnings
            ],
        }


def plan_detail(plan: TravelPlan) -> dict[str, object]:
    """行程进 `job_run` 的那一份。**字段清单写在这里**（命令行/后台/修复 prompt 同一份）。"""
    return {
        "origin": plan.origin,
        "destination": plan.destination,
        "budget": plan.budget,
        "assumptions": list(plan.assumptions),
        "unknown": list(plan.unknown),
        "failed": plan.failed,
        "days": [day_detail(day) for day in plan.days],
        "stop_count": plan.stop_count,
    }


def day_detail(day: TravelDay) -> dict[str, object]:
    return {
        "day": day.day,
        "date": day.date,
        "area": day.area,
        "stay": day.stay,
        "note": day.note,
        "busy_minutes": day.busy_minutes,
        "stops": [stop_detail(stop) for stop in day.stops],
    }


def stop_detail(stop: TravelStop) -> dict[str, object]:
    return {
        "name": stop.name,
        "kind": stop.kind,
        "arrive": stop.arrive,
        "visit_minutes": stop.visit_minutes,
        "travel_minutes": stop.travel_minutes,
        "travel_mode": stop.travel_mode,
        "open_time": stop.open_time,
        "price": stop.price,
        "note": stop.note,
    }


__all__ = ["TravelPlanResult", "day_detail", "plan_detail", "stop_detail"]
