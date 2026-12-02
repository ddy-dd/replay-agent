# src/application/ports/travel_planner.py
"""「把一次出行的要求排成行程的人」端口 —— 应用层只管要一份 `TravelPlan`，
不管它是怎么问出来的。

**跟 `TravelAdvisor` 分开是有意的**（plan §6.6）：读偏好是"从一堆旧事里读出结论"
（一次调用、温度 0、可复现），排行程是"带工具跑几轮、边查地图边写"（要会调工具、
要能改）。塞进一个端口，两件事的失败模式就分不开了 —— 偏好读不出来是"材料不对"，
行程排不出来是"地图没查成 / 模型不会排"，处置完全不同。

**修复（`repair`）不是"重排"**：给上一版 + 校验器挑出来的问题，只改被点到的地方。
不分开的话，一回修复就等于重掷一次骰子，没问题的部分一起被换掉。

实现见 infrastructure/adapters/llm/travel_planner.py。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable

from src.application.dtos.travel_result import TravelBrief
from src.domain.entities.travel_plan import TravelPlan


@dataclass(frozen=True)
class TravelPlanDraft:
    """模型这一轮排出来的东西。

    `failed=True` 是"这一轮没排成"（调用挂了 / 返回读不出来），**跟"排出来是空的"
    是两回事** —— 前者要在流水里报错，后者是一份有意的结果（材料不够就排不出来）。
    """

    plan: TravelPlan = field(default_factory=TravelPlan)
    model: str = ""
    elapsed_ms: int = 0
    rounds: int = 0
    warnings: tuple[str, ...] = ()
    failed: bool = False


@runtime_checkable
class TravelPlanner(Protocol):
    """排一次行程（自己调地图工具，产出一版计划）。

    实现见 `infrastructure/adapters/llm/travel_planner.py`（`LlmTravelPlanner`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（展示、回溯用）。"""

    def plan(
        self,
        *,
        brief: TravelBrief | None,
        request: str,
        context: str = "",
        days: int,
        origin: str,
        destination: str,
        tools: Sequence[object],
        now: datetime | None = None,
    ) -> TravelPlanDraft:
        """排一版行程。

        `request` 是用户**这一句**原话；`context` 是这一趟之前已经说过什么
        （已定槽位 + 上一版行程 + 最近几轮）。**两者别混**：`request` 还要拿去
        校验预算、当 brief 的「你发的那句」，上一版行程混进去会把旧预算带进来。

        `tools` 是**这次允许它用的那几个地图工具**（工具表由调用方给 —— 端口不认识
        地图，也就不该知道有哪几个工具）。工具炸了不带走整条链：错误原样交回模型。
        """

    def repair(
        self,
        *,
        plan: TravelPlan,
        issues: str,
        request: str,
        context: str = "",
        tools: Sequence[object],
        now: datetime | None = None,
    ) -> TravelPlanDraft:
        """按校验器列的问题改一版。`issues` 是已经排好版的问题清单（原样进 prompt）。"""


__all__ = ["TravelPlanDraft", "TravelPlanner"]
