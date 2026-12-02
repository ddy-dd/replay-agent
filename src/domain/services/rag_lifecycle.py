# src/domain/services/rag_lifecycle.py
"""RAG 生命周期 —— 谁该进、谁该缩、谁可以永久留着。全部由代码判定，不经过模型。

规则来自用户的定义（原话落在下面每条 reason 里），阈值来自真实测量：

    小林（热基准）  完整的热周 7.2k ~ 12.3k tok/周
    阿文    （冷基准）  最活跃的一周 1.3k tok/周，近 14 周合计才 1.3k

最冷的热周和 最热的冷周 之间空着 5 倍多，所以门槛放在 3,000 不是拍脑袋 ——
它落在"阿文最活跃周的 2.3 倍"和"小林最冷热周的 43%"之间，两边都不会误判。

（量的是**解析后的正文**：引用回复那串 `<xml>`/`<msg>` 不算 —— 它不是对话内容，
将来也不会进 prompt。这一点一度让基准虚高 14%，见开发侧的测量说明。）

**三条"别翻车"的性质**（都是刻意的）：

1. **迟滞**。准入门槛（3,000）和退出门槛（1,300）不是同一条线，中间留了带宽。
   来回穿越一条线不会引起反复建删。
2. **连续才算数**。"热一周"不算数，得连续 N 周；"冷一周"也不算数，得冷满冷却期。
3. **没记录 = 不达标**。机器分辨不了"没聊"和"没存"，一律往保守的方向判 ——
   宁可让半年档晚生效，也不能把数据缺口当成"聊了半年"。

**准入门槛对所有人一样**：没有"新联系人热一周就进"这一档了（原来按老/新分两档，
用户明确要求去掉），一律连热四周。理由落在 `HeatScale.hot_weeks_required` 上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from src.domain.entities.contact_heat import MONTH, WEEK, HeatSeries

#####去掉这个新老联系人，所有联系人一律连续热一个月才能进rag，热一个月的标准-->连续完成四次热一周的标准，即便是一周直接完成了一个月的标准也不行。
class RagState(str, Enum):
    """索引现在处在哪一档。"""

    OUT = "out"              # 没进 RAG —— 要么不够热，要么已经缩没了
    IN = "in"                # 已进，全量索引
    SHRUNK = "shrunk"        # 冷过一轮，只留了一部分
    PERMANENT = "permanent"  # 连续半年达标，冷也不缩


class RagAction(str, Enum):
    ADMIT = "admit"     # 进
    PROMOTE = "promote"  # 升档到永久保留
    KEEP = "keep"       # 维持
    SHRINK = "shrink"   # 缩索引（**不是全清**，用户明确要求）
    HOLD = "hold"       # 什么都不做 —— 中间地带


@dataclass(frozen=True)
class HeatScale:
    """门槛。单位 tok。

    月亮线不是另拍一个，是按周线折算的（一年 52.14 周 / 12 个月），
    这样"周达标"和"月达标"是同一把尺子。
    """

    hot_per_week: int = 3_000
    cold_per_week: int = 1_300
    months_hot_for_permanent: int = 6      # 连续 6 个月每月达标
    # 准入要连热几周。**对所有人一样，不分新老**（用户的要求，原话见文件开头那条）：
    # 一周顶一个月不算数，得四周**各自**都过线 —— 判据在 `HeatSeries.all_hot` 上，
    # 它逐窗口比，不是拿四周的总和比。
    hot_weeks_required: int = 4

    @property
    def hot_per_month(self) -> int:
        return round(self.hot_per_week * 52.14 / 12)

    @property
    def cold_weeks_required(self) -> int:
        """冷却期一个月。这就是退出条件本身，不用再额外挂一个计时器。"""
        return 4


DEFAULT_SCALE = HeatScale()


@dataclass(frozen=True)
class LifecycleDecision:
    """一次判定。`reason` 是给人看的一句话，`evidence` 是支撑它的具体数字。

    判定必须能解释自己 —— 否则"为什么这个人被踢出去了"永远说不清，
    而这正是最不该说不清的事。
    """

    session_id: str
    action: RagAction
    target: RagState
    reason: str
    evidence: tuple[str, ...] = ()


def _fmt(window) -> str:
    return f"{window.start:%m-%d} {window.tokens}tok"


def decide(
    *,
    session_id: str,
    state: RagState,
    weekly: HeatSeries,
    monthly: HeatSeries,
    scale: HeatScale = DEFAULT_SCALE,
) -> LifecycleDecision:
    """给出这一刻该做什么。判定顺序就是优先级，从上往下第一条命中的说了算。

    顺序是有讲究的：**先看半年档**。否则一个连续热了半年的老联系人，碰上
    某个月冷下来，会被"连续 4 周冷"那条先判去缩索引 —— 而半年档的意思
    恰恰是"他冷下来也不缩"。
    """
    # ---- 1. 半年档：逐月达标，连续 6 个月 ----
    if monthly.all_hot(scale.months_hot_for_permanent, scale.hot_per_month):
        if state in (RagState.OUT, RagState.SHRUNK, RagState.IN):
            return LifecycleDecision(
                session_id=session_id,
                action=RagAction.PROMOTE,
                target=RagState.PERMANENT,
                reason=(
                    f"连续 {scale.months_hot_for_permanent} 个月每月都达到 "
                    f"{scale.hot_per_month} tok，满足「长期热聊」—— 以后冷下来也不缩"
                ),
                evidence=tuple(_fmt(w) for w in monthly.last(scale.months_hot_for_permanent)),
            )
        return LifecycleDecision(
            session_id=session_id,
            action=RagAction.KEEP,
            target=RagState.PERMANENT,
            reason="半年档，维持全量索引",
        )

    # 已经是半年档了就不再往下判 —— 半年档是"冷也不缩"的意思
    if state is RagState.PERMANENT:
        return LifecycleDecision(
            session_id=session_id,
            action=RagAction.KEEP,
            target=RagState.PERMANENT,
            reason="半年档，尚未连续 6 个月达标也不缩（已授予的永久保留不撤销）",
        )

    # ---- 2. 准入：连续四周，每周各自都达到周门槛 ----
    need = scale.hot_weeks_required
    if weekly.all_hot(need, scale.hot_per_week):
        if state is RagState.OUT:
            return LifecycleDecision(
                session_id=session_id,
                action=RagAction.ADMIT,
                target=RagState.IN,
                reason=f"连续 {need} 周 ≥ {scale.hot_per_week} tok/周，进 RAG",
                evidence=tuple(_fmt(w) for w in weekly.last(need)),
            )
        return LifecycleDecision(
            session_id=session_id,
            action=RagAction.KEEP,
            target=RagState.IN,
            reason=f"连续 {need} 周达标，维持全量索引",
            evidence=tuple(_fmt(w) for w in weekly.last(need)),
        )

    # ---- 3. 退出：连续冷却期都低于冷淡门槛 → 缩索引 ----
    if weekly.all_cold(scale.cold_weeks_required, scale.cold_per_week):
        if state in (RagState.IN, RagState.SHRUNK):
            if state is RagState.SHRUNK:
                return LifecycleDecision(
                    session_id=session_id,
                    action=RagAction.KEEP,
                    target=RagState.SHRUNK,
                    reason="已经缩过了，维持（缩索引是幂等的，不会越缩越小）",
                )
            return LifecycleDecision(
                session_id=session_id,
                action=RagAction.SHRINK,
                target=RagState.SHRUNK,
                reason=(
                    f"连续 {scale.cold_weeks_required} 周 < {scale.cold_per_week} tok/周，"
                    f"冷淡满一个月 → **缩索引**（不全清）"
                    f"（状态先记上；数据侧真正按策略删向量还没接，见 rag_shrink）"
                ),
                evidence=tuple(_fmt(w) for w in weekly.last(scale.cold_weeks_required)),
            )
        return LifecycleDecision(
            session_id=session_id,
            action=RagAction.HOLD,
            target=RagState.OUT,
            reason="冷，但本来也没在 RAG 里，没什么可缩的",
        )

    # ---- 4. 中间地带：既没连热够久，也没冷满冷却期 ----
    evidence = tuple(_fmt(w) for w in weekly.last(max(need, scale.cold_weeks_required)))
    if state is RagState.OUT:
        # 从来没进过 RAG 的人，说"防止来回建删"是废话 —— 他压根没东西可删。
        return LifecycleDecision(
            session_id=session_id,
            action=RagAction.HOLD,
            target=RagState.OUT,
            reason=(
                f"不够热（要连续 {need} 周 ≥ {scale.hot_per_week} tok/周），"
                f"也没进过 RAG —— 不用做什么"
            ),
            evidence=evidence,
        )
    return LifecycleDecision(
        session_id=session_id,
        action=RagAction.HOLD,
        target=state,
        reason=(
            f"中间地带：没连热满 {need} 周、也没冷满 {scale.cold_weeks_required} 周 "
            f"→ 不动。**这条就是迟滞**，防止在门槛附近来回建删"
        ),
        evidence=evidence,
    )


@dataclass(frozen=True)
class HeatSnapshot:
    """一个人这一刻的热度全貌，判定和展示都用它。"""

    session_id: str
    display_name: str
    state: RagState
    weekly: HeatSeries
    monthly: HeatSeries
    decision: LifecycleDecision
    extra: dict = field(default_factory=dict)

    def span(self) -> str:
        """参与判定的时间范围。**窗口是空的时候要说得出来** ——
        `--weeks 0` 那种参数会造出空序列，直接取 `windows[0]` 是 IndexError。"""
        if not self.weekly.windows:
            return "（没有窗口）"
        return f"{self.weekly.windows[0].start} ~ {self.weekly.windows[-1].end}"


__all__ = [
    "DEFAULT_SCALE",
    "HeatScale",
    "HeatSnapshot",
    "LifecycleDecision",
    "MONTH",
    "RagAction",
    "RagState",
    "WEEK",
    "decide",
]
