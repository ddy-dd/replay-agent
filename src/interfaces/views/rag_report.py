# src/interfaces/views/rag_report.py
"""把 RAG 生命周期和检索的结果渲染成人看的文本。纯展示，不做任何判断。"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.rag_result import (
    MemoryIndexStats,
    RagStatusResult,
    RagWeeklyReport,
    ReplyIndexStats,
    RetrievalResult,
)
from src.domain.services.memory import MemorySelection
from src.domain.services.rag_lifecycle import HeatScale, HeatSnapshot, RagAction
from src.domain.services.rag_shrink import ShrinkPlan
from src.interfaces.views.layout import clip as _clip

_ACTION_MARK = {
    RagAction.ADMIT: "→ 进",
    RagAction.PROMOTE: "→ 升档",
    RagAction.KEEP: "= 维持",
    RagAction.SHRINK: "↓ 缩",
    RagAction.HOLD: "· 不动",
}

def render_scale(scale: HeatScale) -> str:
    return (
        f"门槛：热 {scale.hot_per_week:,} tok/周　冷 {scale.cold_per_week:,} tok/周　"
        f"半年档 {scale.hot_per_month:,} tok/月 × 连续 {scale.months_hot_for_permanent} 个月\n"
        f"　　　进 RAG：连热 {scale.hot_weeks_required} 周（每周各自都要够，不分新老）　"
        f"缩索引：连冷 {scale.cold_weeks_required} 周"
    )


def _k(tokens: int) -> str:
    return f"{tokens / 1000:.1f}k" if tokens >= 1000 else str(tokens)


def render_status(result: RagStatusResult, *, spark_width: int = 24) -> str:
    lines = [render_scale(result.scale), ""]

    if not result.rows:
        lines.append("（没有可判定的联系人）")
    for row in result.rows:
        snap = row.snapshot
        weekly = snap.weekly
        recent = weekly.last(4)
        recent_text = " ".join(f"{w.start:%m-%d} {_k(w.tokens)}" for w in recent)
        lines.append(
            f"{snap.display_name[:14]:<14} {snap.state.value:<9} "
            f"{weekly.sparkline(width=spark_width)}   "
            f"近 4 周 {recent_text}"
        )
        lines.append(f"{'':<15} {_ACTION_MARK[snap.decision.action]} {snap.decision.reason}")
        if snap.decision.evidence:
            lines.append(f"{'':<15}    证据 {_fmt_evidence(snap.decision.evidence)}")

        monthly_hot = snap.monthly.last(result.scale.months_hot_for_permanent)
        if monthly_hot:
            marks = "".join(
                f"{w.start:%m}{'✓' if w.tokens >= result.scale.hot_per_month else '✗'}"
                for w in snap.monthly.windows[-7:]
            )
            lines.append(f"{'':<15}    逐月（✓=达标）{marks}")
        lines.append("")

    lines.append("图例：`·` = 该周**本地没有记录**（不是没聊，是机器没存）")
    for note in result.notes:
        lines.append(f"说明：{note}")
    for name, error in result.errors:
        lines.append(f"[!] {name}：{error}")
    return "\n".join(lines)


def _fmt_evidence(evidence: tuple[str, ...]) -> str:
    return " · ".join(evidence)


# 同步告警最多摆几条（一个人失败一行，两百个人的告警会把这一轮的重点冲掉）
WARN_SHOWN = 10


def render_weekly(report: RagWeeklyReport) -> str:
    """每周那一轮的：拉了些什么、谁该动。**不摆全表** —— 全表是 `status` 的活，
    这里只留"这周有变化的"和必须说的话，免得每周一封信里全是没动的人。"""
    sync = report.sync
    skipped = f"，挡掉 {sync.skipped_count} 个非真人会话" if sync.skipped_count else ""
    lines = [
        f"[同步] {sync.sessions_synced} 个会话：拉到 {sync.messages_fetched} 条，"
        f"新增 {sync.messages_saved} 条{skipped}"
    ]
    if report.sync_error:
        # 同步整段没跑成时上面那行是 0 个会话 —— 不补这句，看着像"这周没人聊"。
        lines.append(f"[!] 同步没成：{report.sync_error}")

    moved = report.moved
    if not moved:
        lines.append(
            f"[状态] 没人动（扫了 {len(report.status.rows)} 人，都在维持）"
            + ("" if report.applied else "　—— 本轮是 dry run，本来也不落盘")
        )
    else:
        lines.append(
            f"[状态] {len(moved)} 人{'推进了' if report.applied else '该动（dry run，**没落盘**）'}："
        )
        for row in moved:
            snap = row.snapshot
            # 状态自己就把动作说清楚了（out→in 就是进、in→shrunk 就是缩），
            # 不再叠一个"→ 进"的标记 —— 一行里说两遍同一件事
            lines.append(
                f"  {snap.display_name[:14]:<14} {snap.state.value} → {snap.decision.target.value}"
            )
            lines.append(f"  {'':<14} {snap.decision.reason}")

    for warning in sync.warnings[:WARN_SHOWN]:
        lines.append(f"[!] {warning}")
    if len(sync.warnings) > WARN_SHOWN:
        lines.append(f"[!] 还有 {len(sync.warnings) - WARN_SHOWN} 条同步告警没说")
    for name, error in report.status.errors:
        lines.append(f"[!] {name}：{error}")
    if report.status.errors:
        lines.append("（上面这些人这轮没算成，不是「没动」，别当成结论）")

    lines.append("看全表：python -m src.interfaces.cli.rag_cli status")
    return "\n".join(lines)


def render_shrink_comparison(snapshot: HeatSnapshot, plans: list[ShrinkPlan]) -> str:
    lines = [
        f"{snapshot.display_name}：缩索引会缩成什么样（候选并排，**尚未选定**）",
        f"参与比较的历史：{snapshot.span()}，共 {len(snapshot.weekly.windows)} 周",
        "",
    ]
    if not snapshot.weekly.windows:
        lines.append("（没有窗口可比 —— 参数（如 --weeks 0）没给出任何周，先给它一段历史再说）")
        return "\n".join(lines)
    total = sum(plan.kept_tokens + plan.dropped_tokens for plan in plans[:1]) or 1


def render_index_stats(stats: ReplyIndexStats) -> str:
    return f"[索引] {stats.session_id}\n       {stats.describe()}"


def render_retrieval(result: RetrievalResult, *, preview: int = 60) -> str:
    lines = [f"查询：{result.query}", ""]
    if not result.hits:
        lines.append("  没找到相似的过往回复。")
        return "\n".join(lines)
    for index, hit in enumerate(result.hits, 1):
        when = f"{hit.when:%Y-%m-%d %H:%M}"
        lines.append(f"  {index}. 相似度 {hit.score:.3f}　{when}")
        lines.append(f"     对方说：{_clip(hit.stimulus, preview)}")
        lines.append(f"     我当时回：{_clip(hit.response, preview)}")
        lines.append("")
    lines.append(
        "（占位嵌入只认字面重合，检索质量**不能**当结论 —— 换真嵌入之后才算数）"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- 细节记忆

def render_memory_index(stats: Sequence[MemoryIndexStats]) -> str:
    """灌库一轮的账：一个人一行，最后合计。

    **"几次调用"是这里唯一跟钱有关的数** —— 条数多不等于贵，一次调用能塞 10 条。
    """
    if not stats:
        return "没有可灌的人（库里还没有一件事 —— 先跑画像刷新，事实从那里来）"
    lines = ["【灌进记忆库】"]
    lines.extend("  " + item.describe() for item in stats)
    if not any(item.dry_run for item in stats):
        embedded = sum(item.embedded for item in stats)
        calls = sum(item.batches for item in stats)
        lines.append(
            f"  合计：嵌入 {embedded} 条 / {calls} 次调用"
            f"（{stats[0].dimension} 维，{stats[0].model}）"
        )
    return "\n".join(lines)


def render_memory_recall(
    selection: MemorySelection, *, who: str = "", query: str = ""
) -> str:
    """检索出来什么 —— 按相关度排（**第一条最像**），每条带它什么时候说的。

    这里就是给眼睛看的：判断"检索到底靠不靠谱"只能靠翻这份名单，
    别信任何一句"效果不错"。
    """
    lines = [f"【{who or '这个人'}的记忆】{selection.describe()}"]
    if query:
        lines.append(f"  按这句话找的：{_clip(query, 80)}")
    if not selection.items:
        return "\n".join(lines)
    lines.append("")
    for index, item in enumerate(selection.items, 1):
        when = f"{item.observed_at:%Y-%m-%d}　" if item.observed_at else ""
        # 相关度要露出来：判断阈值（0.60）是不是合适，只能看这一列跟眼睛的判断
        # 对不对得上。关键词那条路没算分（None）—— 别印成 0.00。
        score = f"相似度 {item.score:.3f}　" if item.score is not None else ""
        lines.append(f"  {index}. {score}{when}{item.statement}")
    return "\n".join(lines)


__all__ = [
    "render_index_stats",
    "render_memory_index",
    "render_memory_recall",
    "render_retrieval",
    "render_scale",
    "render_shrink_comparison",
    "render_status",
    "render_weekly",
]
