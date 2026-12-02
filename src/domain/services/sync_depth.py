# src/domain/services/sync_depth.py
"""本地该留多深 —— 由热度决定，纯代码。

**为什么需要这个**：原来同步只有"从水位线往后拉"这一条路，而第一次同步会把水位线
钉死在最新那一条上，更早的记录**再也没有任何路径去拿**。实测 `小林`：
10,611 条真实历史，库里能留住 200 条（1.9%），而且覆盖率**跟轮询多勤快完全无关**
（3 天 / 4 天 / 7 天跑一遍，都是 200 条）—— 瓶颈不是频率，是库里压根没有回填的入口。

而"该补到多深"这件事只能由热度回答：

    小林  近 14 周 40.4k tok  →  要补几千条
    阿文      近 14 周  1.3k tok  →  几百条就够，多拉纯浪费

**冷的人不用补，热的人必须补。** 这跟 RAG 的准入是同一个判断，只是用途不同
（那边决定"进不进索引"，这边决定"要不要往过去挖"）。

**没有底线。** 留记录的唯一用途是**喂画像**（`profile_refresh` 读本地全量记录，
切片段 → 抽事实 → 出关系卡）；回复时不翻原始记录，只把画像 + 当前对话发给模型。
所以"冷"就等于"没什么可画像的" —— 把这种人往回挖纯属浪费，更不该编一个
"起码留 N 条"的下限出来：人家一辈子就 24 条，你要 300，那 276 条根本不存在，
计划里却天天写着"还差 276"。

**也不留余量。** 曾经有个 `HEADROOM = 1.1`，说是"免得边界那几周被切掉" —— 没有任何
依据：近 12 周量出来多少就留多少，跟"该留多深"这个问题的答案本来就该是同一个数，
乘 1.1 只是让日志里多一个解释不清的偏差。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.contact_heat import HeatSeries

DEFAULT_DEPTH_WEEKS = 12      # 回填到"最近这 12 周的量"就够了
DEFAULT_CEILING = 20_000      # 再热也别无限挖：一轮同步的成本得有个上界


@dataclass(frozen=True)
class DepthTarget:
    """补到多少条，以及凭什么。带上依据是为了能跟人解释，也能打进日志。"""

    messages: int
    reason: str
    recent_weeks: int = 0
    recent_messages: int = 0
    hit_ceiling: bool = False


def target_messages(
    weekly: HeatSeries,
    *,
    weeks: int = DEFAULT_DEPTH_WEEKS,
    ceiling: int = DEFAULT_CEILING,
) -> DepthTarget:
    """按最近几周的真实消息量算本地要留多深。

    `weekly.messages` 来自热度探测（直接问 wechat-cli），**不是本地库的条数** ——
    本地库的条数正是我们要修的那个数，拿它当依据等于自己给自己发卷子。

    聊得少就留得少，没有下限；一条没聊就是 0（不补）。
    """
    recent = weekly.last(weeks)
    measured = sum(window.messages for window in recent)

    if measured == 0:
        return DepthTarget(
            messages=0,
            reason=f"近 {len(recent)} 周一条没聊 → 不用往回补",
            recent_weeks=len(recent),
            recent_messages=0,
        )

    if measured > ceiling:
        return DepthTarget(
            messages=ceiling,
            reason=f"近 {len(recent)} 周聊了 {measured} 条，热得没边，按上限留 {ceiling} 条",
            recent_weeks=len(recent),
            recent_messages=measured,
            hit_ceiling=True,
        )
    return DepthTarget(
        messages=measured,
        reason=f"近 {len(recent)} 周聊了 {measured} 条 → 留 {measured} 条",
        recent_weeks=len(recent),
        recent_messages=measured,
    )


__all__ = [
    "DEFAULT_CEILING",
    "DEFAULT_DEPTH_WEEKS",
    "DepthTarget",
    "target_messages",
]
