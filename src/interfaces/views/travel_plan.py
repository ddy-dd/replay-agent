# src/interfaces/views/travel_plan.py
"""把一次行程渲染成给人看的样子。

**顺序是有讲究的**：先说"这份行程凭什么"（材料、目的地是哪来的）和"校验挑出了什么"，
再摆每天怎么走 —— 反过来摆的话，人会先照着走，最后才发现那些"猜的""没定下来"。

**每一处不确定都带标记**：营业时间/票价是地图给的还是空的、校验是过了还是有要改的、
修复那一轮留没留用。`--json` 打的是同一份 `to_detail()`，命令行看到的和后台看到的
是同一批字段。

**假地图要写在最上面**：`--fake-map` 排出来的行程只是一条链路跑通了，**不能照着走**。
不说清楚的话，屏幕上那份漂亮的行程会被当成真的。
"""

from __future__ import annotations

from src.application.dtos.travel_plan_result import TravelPlanResult
from src.application.dtos.travel_result import WHO_BOTH, WHO_CONTACT, WHO_USER
from src.domain.entities.travel_plan import (
    STOP_FOOD,
    STOP_STAY,
    STOP_TRANSIT,
    TravelDay,
    TravelStop,
)

from src.interfaces.views.layout import clip as _clip, duration as _duration, head as _head

_WHO = {WHO_CONTACT: "TA", WHO_USER: "我", WHO_BOTH: "两人"}
_KIND = {STOP_STAY: "住", STOP_TRANSIT: "车站", STOP_FOOD: "吃"}
_MODE = {"walking": "走路", "driving": "开车", "transit": "公交/地铁", "riding": "骑车"}
# 假地图排出来的行程**不能照着走** —— 这一句必须显眼
FAKE_NOTE = (
    "这份是离线假地图排的（只为把链路跑通）：地名、距离、营业时间都是编的，"
    "别照着走。接上高德之后再排一遍才算数。"
)


def render_travel_plan_chat(result: TravelPlanResult) -> str:
    """**微信里那一版**：窄、短、能一路读下来。

    命令行那套 `════` 表格在微信里会糊成一片：一行的宽度够放一句，`↓ 开车 19 分钟`
    这种对齐靠空格撑，手机上一换行就对不齐。所以这里换成**一行一个点**：

        第1天 11-01 西湖湖滨
         10:00 杭州东站（车站）
         10:40 西湖（待2小时，开车10分钟）

    **该说的照样说**：假地图、校验挑出的问题、地图没给的东西、这一轮查了几次。
    行程再好看，看着像"已经查好订好"才是最坏的结果。
    """
    lines: list[str] = []
    plan = result.plan
    who = _who(result)
    took = f" · {result.elapsed_ms / 1000:.0f} 秒" if result.elapsed_ms else ""
    lines.append(f"【{plan.destination or '行程'} · {len(plan.days)} 天】{who}{took}")
    if result.map_provider == "fake":
        lines.append("⚠ 离线假地图排的：地名和交通时间是编的，别照着走")

    if result.blocked_reason:
        lines += ["", result.blocked_reason]
        return "\n".join(lines)
    if not plan.ok:
        lines.append("")
        lines.append(result.warnings[-1] if result.warnings else "这一版没排出行程")
        return "\n".join(lines)

    for day in plan.days:
        when = f" {day.date[5:]}" if day.date else ""
        lines.append(f"第{day.day}天{when} {day.area}".rstrip())
        for stop in day.stops:
            line = f" {stop.arrive or '--:--'} {stop.name}"
            if stop.kind in _KIND:
                line += f"（{_KIND[stop.kind]}）"
            rest = []
            if stop.visit_minutes:
                rest.append(f"待 {_stay(stop.visit_minutes)}")
            if stop.travel_minutes:
                rest.append(f"{_MODE.get(stop.travel_mode, '过去')}{stop.travel_minutes}分钟")
            lines.append(line + (" · " + " · ".join(rest) if rest else ""))
        if day.stay:
            lines.append(f" 住：{_clip(day.stay, 30)}")

    report = result.report
    if report is not None:
        # **说留下的那版**（2026-10-23 真跑：行程是改过的那版，校验却还在念改之前的问题，
        # 看着像"明明有问题还说改好了"）
        current = result.repaired if (result.repair_kept and result.repaired) else report
        if current.ok:
            line = "校验：过了"
            if result.repair_kept:
                line += f"（改之前 {len(report.high)} 条要改，都改掉了）"
            lines.append(line)
        else:
            lines.append(f"校验：{len(current.high)} 条要改 —— {current.high[0].message}")
            if len(current.high) > 1:
                lines.append(f"（另外还有 {len(current.high) - 1} 条，后台能看全）")
        if result.repaired is not None and not result.repair_kept:
            lines.append(
                f"改过一版没变好（还剩 {len(result.repaired.high)} 条），留了原来那版"
            )
    weather = _weather_line(result)
    if weather:
        lines.append(f"天气：{_clip(weather.replace('　', '；'), 60)}")
    if plan.budget:
        lines.append(f"预算：{_clip(plan.budget, 60)}")
    if plan.unknown:
        lines.append(f"没定下来的：{_clip('；'.join(plan.unknown), 60)}")
    ledger = result.ledger
    if ledger is not None and ledger.calls:
        lines.append(f"（地图查了 {sum(ledger.calls.values())} 次{_error_tail(ledger)}）")
    return "\n".join(lines)


def _error_tail(ledger) -> str:
    """「N 次没查成 / N 次是额度挡回去的」—— **两种分开说**。

    混成一句"9 次没查成"会让人以为高德挂了，其实那几次是这一趟的额度用完、
    工具如实挡回去的（见 `MapLedger.quota_refusals`）。
    """
    parts: list[str] = []
    if ledger.failures:
        parts.append(f"，{len(ledger.failures)} 次没查成")
    if ledger.quota_refusals:
        parts.append(f"，{len(ledger.quota_refusals)} 次是额度用完挡回去的")
    return "".join(parts)


def render_travel_plan(result: TravelPlanResult, *, show_evidence: bool = False) -> str:
    lines = _head(f"旅游行程：{_who(result)}", _subtitle(result))
    if result.map_provider == "fake":
        lines += [f"[!] {FAKE_NOTE}", ""]

    for warning in result.warnings:
        lines.append(f"[!] {warning}")
    if result.blocked_reason:
        lines += [f"[!] {result.blocked_reason}", ""]
        return "\n".join(lines)

    lines.append(f"【怎么排的】{_how(result)}")
    if result.report is not None:
        lines += _validation_lines(result)
    weather = _weather_line(result)
    if weather:
        lines.append(f"【天气（地图给的预报）】{weather}")
    lines.append("")

    if not result.plan.ok:
        lines.append("（这一版没排出行程 —— 见上面的 [!]）")
        return "\n".join(lines)

    for day in result.plan.days:
        lines += _day(day)
    if result.plan.budget:
        lines += [f"【预算】{_clip(result.plan.budget, 160)}", ""]
    if result.plan.assumptions:
        lines.append("【按什么算的】")
        lines += [f"  · {_clip(item, 110)}" for item in result.plan.assumptions]
        lines.append("")
    if result.plan.unknown:
        lines.append("【没定下来的】")
        lines += [f"  ? {_clip(item, 110)}" for item in result.plan.unknown]
        lines.append("")
    lines.append(f"【这一轮地图】{_map_line(result)}")
    if show_evidence and result.brief is not None:
        lines += ["", *_brief_block(result)]
    return "\n".join(lines)


def _who(result: TravelPlanResult) -> str:
    evidence = result.brief.evidence if result.brief else None
    return (evidence.contact or evidence.asked_for) if evidence else "（没带偏好材料）"


def _subtitle(result: TravelPlanResult) -> str:
    bits = []
    if result.model:
        bits.append(result.model)
    if result.elapsed_ms:
        bits.append(_duration(result.elapsed_ms))
    if result.plan.stop_count:
        bits.append(f"{len(result.plan.days)} 天 {result.plan.stop_count} 个点")
    return " · ".join(bits)


def _how(result: TravelPlanResult) -> str:
    """这一版凭的是哪份材料、目的地在哪、起点是哪。"""
    evidence = result.brief.evidence if result.brief else None
    bits = []
    if evidence is not None:
        bits.append(f"材料 {len(evidence.items)} 条（{evidence.retrieval or '关键词'}检索）")
        if evidence.request:
            bits.append(f"你说：{_clip(evidence.request, 80)}")
    else:
        bits.append("这次没攒偏好材料")
    if result.plan.origin:
        bits.append(f"从 {result.plan.origin} 出发")
    if result.plan.destination:
        bits.append(f"目的地 {result.plan.destination}")
    return "；".join(bits)


def _validation_lines(result: TravelPlanResult) -> list[str]:
    """校验那段：**一行一个头，问题缩进摆下面** —— 全塞一行的话后面的问题会顶到行首，
    看着像正文，读的人分不出哪句是行程、哪句是"这里有问题"。"""
    report = result.report
    if report is None:
        return ["【校验】（没跑）"]
    tail = ""
    if result.repaired is not None:
        tail = (
            "；改过一版，留用了新版"
            if result.repair_kept
            else f"；改过一版没变好（还剩 {len(result.repaired.high)} 条要改），保留原来那版"
        )
    passed = f"过了（{report.checks.get('days', 0)} 天、{report.checks.get('stops', 0)} 个点）"
    if report.ok:
        return [f"【校验】{passed}{tail}"]
    if result.repair_kept and result.repaired is not None and result.repaired.ok:
        # 留下的是改过的那版：**它现在是干净的**，上面那些是"改之前挑出来的"
        return [
            f"【校验】改过一版，现在是干净的（改之前 {len(report.high)} 条要改）{tail}",
            *[f"    · 改之前：{issue.line()}" for issue in report.issues],
        ]
    lines = [
        f"【校验】{len(report.high)} 条要改、{len(report.issues) - len(report.high)} 条提示{tail}"
    ]
    lines += [f"    · {issue.line()}" for issue in report.issues]
    return lines


def _day(day: TravelDay) -> list[str]:
    when = f"{day.date} " if day.date else ""
    area = f"　{day.area}" if day.area else ""
    lines = [f"【第 {day.day} 天】{when}{area}".rstrip()]
    for index, stop in enumerate(day.stops):
        if index and stop.travel_minutes:
            how = _MODE.get(stop.travel_mode, stop.travel_mode or "过去")
            lines.append(f"    ↓ {how} {stop.travel_minutes} 分钟")
        lines.append(f"  {stop.arrive or '--:--'}  {_stop_line(stop)}")
        if stop.note:
            lines.append(f"          {_clip(stop.note, 100)}")
    if day.stay:
        lines.append(f"  住：{_clip(day.stay, 80)}")
    if day.note:
        lines.append(f"  {_clip(day.note, 100)}")
    lines.append("")
    return lines


def _stop_line(stop: TravelStop) -> str:
    bits = [stop.name]
    if stop.kind in _KIND:
        bits.append(f"（{_KIND[stop.kind]}）")
    if stop.visit_minutes:
        bits.append(f"待 {_stay(stop.visit_minutes)}")
    facts = []
    if stop.open_time:
        facts.append(f"营业 {stop.open_time}")
    if stop.price:
        facts.append(stop.price)
    tail = f"　{' · '.join(facts)}" if facts else ""
    return " ".join(bits) + tail


def _stay(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes / 60
    return f"{hours:.1f} 小时".replace(".0 ", " ")


def _weather_line(result: TravelPlanResult) -> str:
    """地图给的那几天预报。**没查过就不写这一行** —— 空着比"天气未知"清楚。"""
    ledger = result.ledger
    if ledger is None or not result.plan.destination:
        return ""
    return "　".join(item.line() for item in ledger.forecast(result.plan.destination))


def _map_line(result: TravelPlanResult) -> str:
    ledger = result.ledger
    if ledger is None or not ledger.calls:
        return "一次都没查成 —— 行程里的地名和时间没有出处"
    parts = "、".join(f"{name} {count} 次" for name, count in ledger.calls.items())
    tail = ""
    if ledger.failures:
        tail += f"；{len(ledger.failures)} 次没查成（{_clip(ledger.failures[0], 60)}）"
    if ledger.quota_refusals:
        tail += f"；{len(ledger.quota_refusals)} 次额度用完挡回去了"
    return f"{sum(ledger.calls.values())} 次（{parts}）{tail}"


def _brief_block(result: TravelPlanResult) -> list[str]:
    brief = result.brief
    if brief is None:
        return []
    lines = [f"【偏好材料 {len(brief.evidence.items)} 条】"]
    for item in brief.destinations:
        lines.append(f"  → {item.line()}")
    for item in brief.preferences:
        lines.append(f"  · {item.line()}")
    for item in brief.constraints:
        lines.append(f"  · {item.line()}")
    for item in brief.unknown:
        lines.append(f"  ? {item}")
    for entry in brief.evidence.items:
        who = _WHO.get(entry.who, entry.who)
        lines.append(f"  {entry.date} [{who}/{entry.source}] {_clip(entry.text, 80)}")
    return lines


__all__ = ["FAKE_NOTE", "render_travel_plan", "render_travel_plan_chat"]
