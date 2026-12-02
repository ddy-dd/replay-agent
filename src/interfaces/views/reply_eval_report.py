# src/interfaces/views/reply_eval_report.py
"""评测报告的两种打法：给人看的、给机器看的。

给人看的这份**必须把真实回复和候选并排摆出来** —— 分数只是索引，真正拍板的是你
扫一眼之后那句"像不像我"。所以哪怕分数一样，也要能一条条看过去。

口径写死在表头：命中率的分母是**评上分的样本**，没跑成的、裁判没给分的都在下面
单独列出来 —— 一行"45%"如果没说清楚分母是什么，就是个骗人的数。
"""

from __future__ import annotations

import json

from src.application.dtos.reply_eval_result import SCALE_MAX, EvalReport, EvalSample
from src.interfaces.views.layout import duration

_SEP = "─" * 60


def render_eval_report(report: EvalReport, *, show_skipped: int = 5) -> str:
    if report.blocked:
        return f"[评测] 跑不起来：{report.blocked_reason}"

    lines: list[str] = []
    title = f"[评测] {report.contact}"
    if report.session_id:
        title += f"（{report.session_id}）"
    if report.dry_run:
        title += "　—— dry run：只抽了题，一条模型都没调"
    lines.append(title)
    lines.append(
        f"模型：写候选 {report.advisor_model or '（未知）'} / "
        f"裁判 {report.judge_model or '（未知）'}"
    )

    if report.dry_run:
        tail = ""
        if report.blind:
            tail = f"，其中 {len(report.blind)} 条对方全是语音/图片（盲猜，别当真）"
        lines.append(f"抽到 {len(report.samples)} 条（答案是「真实」那一栏）{tail}")
    else:
        scored = report.scored
        lines.append(
            f"样本 {len(report.samples)} 条：评上分 {len(scored)} 条 → "
            f"命中 {report.hits} 条（{report.hit_rate:.0%}），均分 "
            f"{report.mean_score:.1f}/{SCALE_MAX}"
        )
        notes = []
        hit = sum(1 for s in scored if s.verdict == "partial")
        miss = sum(1 for s in scored if s.verdict == "miss")
        notes.append(f"沾边 {hit} / 不沾边 {miss}")
        if report.refused:
            notes.append(f"只说明原因 {len(report.refused)}")
        if report.unscored:
            notes.append(f"裁判没评上 {len(report.unscored)}")
        if report.failed:
            notes.append(f"没跑成 {len(report.failed)}")
        if report.blind:
            # 这条最容易看错：分母没毛病，是**题目没给内容**（对方全是语音/图片）
            notes.append(f"盲猜 {len(report.blind)}（对方全是语音/图片）")
        lines.append("　　　　" + "；".join(notes) + "（这几类都不进命中率的分母）")
        if report.elapsed_ms:
            lines.append(f"耗时 {duration(report.elapsed_ms)}")
        if report.usage:
            lines.extend(f"　　　　{part}" for part in report.usage.splitlines())

    if report.skipped:
        lines.append("")
        lines.append(f"没抽成样本的 {len(report.skipped)} 处（前 {show_skipped} 条）：")
        lines.extend(f"  · {item}" for item in report.skipped[:show_skipped])
        if len(report.skipped) > show_skipped:
            lines.append(f"  · …… 还有 {len(report.skipped) - show_skipped} 条")

    for index, sample in enumerate(report.samples, start=1):
        lines.append("")
        lines.append(_SEP)
        lines.extend(_render_sample(index, sample, dry_run=report.dry_run))
    return "\n".join(lines)


def _render_sample(index: int, sample: EvalSample, *, dry_run: bool) -> list[str]:
    when = f"{sample.when:%m-%d %H:%M}" if sample.when else "（时间未知）"
    if dry_run:
        head = f"[{index}] {when}"
    elif sample.error and not sample.candidates:
        head = f"[{index}] {when}　没跑成：{sample.error}"
    elif sample.refusal_only:
        head = f"[{index}] {when}　模型没给候选，只说明了原因（这条没法比）"
    elif not sample.candidates:
        head = f"[{index}] {when}　候选 0 条"
    elif sample.score is None:
        # 候选在、分没评上：**别拿 None 冒充分数**，也别把它悄悄吞掉
        reason = f"：{sample.error}" if sample.error else ""
        head = f"[{index}] {when}　裁判没给分{reason}"
    else:
        head = f"[{index}] {when}　裁判 {sample.score}/{SCALE_MAX}（{sample.verdict or '—'}）"

    lines = [head, f"  对方：{_one_line(sample.stimulus)}", f"  真实：{_one_line(sample.actual)}"]
    if sample.blind:
        lines.append("  （对方那几句只有语音/图片，内容看不到 —— 这条是盲猜）")
    if sample.candidates:
        for position, text in enumerate(sample.candidates, start=1):
            # ★ 标在裁判认为最像的那条上 —— 一眼看出"它自己知道哪条对"
            mark = " ★" if sample.best and text.strip() == sample.best.strip() else ""
            lines.append(f"  候选{position}：{_one_line(text)}{mark}")
    if sample.refusal:
        lines.append(f"  说明：{_one_line(sample.refusal)}")
    if sample.why:
        lines.append(f"  裁判说：{_one_line(sample.why)}")
    if sample.elapsed_ms:
        lines.append(f"  耗时：{duration(sample.elapsed_ms)}")
    return lines


def render_eval_json(report: EvalReport, *, indent: int = 2) -> str:
    """给机器看的那一份 —— **就是进 `job_run` 的那份**（`EvalReport.to_detail`）。

    存下来是为了跟下一版比（改了 prompt 之后分数动了多少）。

    为什么不在这里另拼一个 dict：同一轮评测，`--out` 存下来的和页面上看到的那份
    必须是同一份数据，两处各自维护迟早分叉（一处加了字段另一处没有，还不报错）。
    这里只负责缩进。
    """
    return json.dumps(report.to_detail(), ensure_ascii=False, indent=indent)


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


__all__ = ["render_eval_json", "render_eval_report"]
