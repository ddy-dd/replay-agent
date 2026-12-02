# src/interfaces/views/travel_brief.py
"""把旅游 brief 渲染成给人看的样子。

跟回复建议同一个原则：**先让人判断这份 brief 值不值得信，再看结论**。所以开头先写
"材料是怎么来的"（翻了多少条旧事、扫了多少条原话、走的是检索还是关键词），然后才摆
目的地 / 偏好 / 约束 / 没依据的。

**证据一条不删地摆在下面**：这份东西的全部价值就是"结论能不能核对回原话"。
`--evidence-only` 打的是同一份材料，只是不带结论 —— 先看捞得对不对，再花钱归纳。
"""

from __future__ import annotations

from src.application.dtos.travel_result import (
    SOURCE_FACT,
    SOURCE_MESSAGE,
    SOURCE_REQUEST,
    WHO_BOTH,
    WHO_CONTACT,
    WHO_USER,
    TravelBrief,
    TravelEvidenceSet,
)

from src.interfaces.views.layout import clip as _clip, duration, head as _head

_WHO = {WHO_CONTACT: "TA", WHO_USER: "我", WHO_BOTH: "两人"}
_SOURCE = {SOURCE_FACT: "旧事", SOURCE_MESSAGE: "原话", SOURCE_REQUEST: "你说"}


def _material(evidence: TravelEvidenceSet) -> str:
    """材料概览那一行 —— 这次到底看了多少东西。"""
    how = evidence.retrieval or "关键词"
    bits = [f"{how}检索", f"旧事 {evidence.facts_total} 条"]
    if evidence.facts_indexed and evidence.facts_indexed != evidence.facts_total:
        # 索引比事实旧是检索那条路的常态（灌库是手动的一步）—— 不说的话，
        # "索引里没有"会被当成"没发生过"
        bits.append(f"（索引里 {evidence.facts_indexed} 条）")
    bits.append(f"扫了最近 {evidence.scanned} 条原话")
    if evidence.days:
        bits.append(f"只看最近 {evidence.days} 天")
    return "；".join(bits)


def _evidence_block(evidence: TravelEvidenceSet) -> list[str]:
    lines = [f"【材料 {len(evidence.items)} 条】{_material(evidence)}"]
    for item in evidence.items:
        who = _WHO.get(item.who, item.who)
        how = _SOURCE.get(item.source, item.source)
        score = f" {item.score:.2f}" if item.score is not None else ""
        lines.append(f"  {item.date} [{who}/{how}{score}] {_clip(item.text, 90)}")
    return lines


def render_travel_evidence(evidence: TravelEvidenceSet) -> str:
    """只打材料（`--evidence-only`）：不花钱，先看捞得对不对。"""
    lines = _head(f"旅游材料：{evidence.contact or evidence.asked_for}", evidence.session_id)
    if evidence.blocked_reason:
        return "\n".join([*lines, f"[!] {evidence.blocked_reason}"])
    lines += _evidence_block(evidence)
    for warning in evidence.warnings:
        lines.append(f"  [!] {warning}")
    return "\n".join(lines)


def render_travel_brief(brief: TravelBrief, *, show_evidence: bool = True) -> str:
    evidence = brief.evidence
    subtitle = (
        f"{brief.model or '（没调模型）'} · {duration(brief.elapsed_ms)}"
        if brief.elapsed_ms
        else "（没调模型）"
    )
    lines = _head(f"旅游偏好：{evidence.contact or evidence.asked_for}", subtitle)
    lines.append(f"【材料】{_material(evidence)}")
    if evidence.request:
        lines.append(f"【你发的】{_clip(evidence.request, 120)}")
    lines.append("")

    if evidence.blocked_reason:
        lines += [f"[!] {evidence.blocked_reason}", ""]

    if not brief.ok:
        # 空手跟"读不成"要分开说：一个是有意的结论（材料里确实没依据），
        # 一个是这一轮没跑成。混成一句话，看的人会去查材料，其实是模型挂了。
        lines.append(
            "（模型没读成 —— 见下面的 [!]，材料不一定有问题）"
            if brief.failed
            else "（材料里没有出门玩的依据，没硬写）"
        )
    else:
        if brief.destinations:
            lines.append(f"【可能想去哪（{len(brief.destinations)} 条）】")
            for item in brief.destinations:
                lines.append(f"  · {item.line()}")
                for quote in item.evidence:
                    lines.append(f"      依据：{_clip(quote, 80)}")
            lines.append("")
        for title, notes in (("偏好", brief.preferences), ("约束", brief.constraints)):
            if not notes:
                continue
            lines.append(f"【{title}（{len(notes)} 条）】")
            for item in notes:
                lines.append(f"  · {item.line()}")
                for quote in item.evidence:
                    lines.append(f"      依据：{_clip(quote, 80)}")
            lines.append("")
    if brief.unknown:
        # 「说不出来」跟「没提过」是两回事，但都得摆出来 —— 空着比写错强，
        # 可空着不说，看的人会以为已经查全了
        lines.append(f"【没依据（{len(brief.unknown)} 条）】")
        lines += [f"  ? {item}" for item in brief.unknown]
        lines.append("")

    for warning in brief.warnings:
        lines.append(f"[!] {warning}")
    if show_evidence:
        lines.append("")
        lines += _evidence_block(evidence)
    return "\n".join(lines)


__all__ = ["render_travel_brief", "render_travel_evidence"]
