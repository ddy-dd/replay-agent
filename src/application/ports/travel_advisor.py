# src/application/ports/travel_advisor.py
"""「把一堆旧事读成一份 brief 的人」端口 —— 应用层只管要一份归纳，不管 prompt
长什么样、模型是谁。

**它不做检索**：捞证据是应用层的事（那一步不花钱、可复现），这里只把捞好的原文
读成结论。分开的理由很实在 —— 归纳错了要能重跑，而重跑一次不该把检索也重做一遍。

实现见 infrastructure/adapters/llm/travel_advisor.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from src.application.dtos.travel_result import TravelDestination, TravelNote


@dataclass(frozen=True)
class TravelDraft:
    """模型读完材料交回来的那份归纳。

    **一条都没读出来是正常结果**（材料确实没提过旅游），不要硬凑 —— 那种时候
    `unknown` 里会写明"没聊过"。**这跟"没读成"是两回事**，所以另开一个 `failed`：

        failed=False + 空结论  = 读了，材料里确实没依据   -> 有意的结果
        failed=True            = 调用挂了 / 返回不是 json -> 这一轮没给成
    """

    destinations: tuple[TravelDestination, ...] = ()
    preferences: tuple[TravelNote, ...] = ()
    constraints: tuple[TravelNote, ...] = ()
    unknown: tuple[str, ...] = ()
    failed: bool = False       # 模型没读成（超时、返回不合法）—— 不是"材料里没有"
    model: str = ""
    elapsed_ms: int = 0
    warnings: tuple[str, ...] = field(default=())


@runtime_checkable
class TravelAdvisor(Protocol):
    """把 `TravelEvidenceSet` 归纳成一份 brief。

    实现见 `infrastructure/adapters/llm/travel_advisor.py`（`LlmTravelAdvisor`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（展示、回溯用）。"""

    def read(self, evidence) -> TravelDraft:
        """读材料，交一份归纳。

        拿不准的一律标 `inferred`（写出来时标「猜的」），**不设"必须有原文才准写"
        的门槛** —— 那会把新联系人和口误全挡在外面。分不清是 TA 的偏好还是我的，
        宁可放进 `unknown`，也别写成 TA 的。
        """
