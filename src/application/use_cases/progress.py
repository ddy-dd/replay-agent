# src/application/use_cases/progress.py
"""收集一条链上的进度，按节奏往出口发，同时留给后台。

两个容易做错的地方，都在这里挡住：

1. **刷屏**：每完成一步就发一句，几步挤在一秒里会变成一串微信气泡。相邻两次
   发送至少隔 `MIN_INTERVAL` 秒；**被压掉的事件仍然记进后台**，只是不往出口发。
   `failed` 例外：失败那句话必须让用户看到，不压。
2. **进度把答案带崩**：出口发送失败（WebSocket 断了、stderr 关了）只打一行日志，
   最终答案照发。进度是旁路，不是主链的一部分。
"""

from __future__ import annotations

import sys
import time
from datetime import datetime

from src.application.dtos.progress import FAILED, ProgressEvent
from src.application.ports.progress import ProgressSink

# 相邻两次出口发送的最小间隔。压掉的是"发送"，不是"记录" —— 后台仍然完整。
MIN_INTERVAL = 1.5


class ProgressReporter:
    """一条 run 一个。链上每完成一个动作就 `emit` 一次。"""

    def __init__(
        self,
        sink: ProgressSink | None = None,
        *,
        min_interval: float = MIN_INTERVAL,
    ) -> None:
        self._sink = sink
        self._min_interval = min_interval
        self._started = time.monotonic()
        self._last_sent: float | None = None
        self._events: list[ProgressEvent] = []

    def emit(self, stage: str, text: str) -> ProgressEvent:
        """自己造一条事件（链上写完一句话就调它）。"""
        now = time.monotonic()
        return self.accept(
            ProgressEvent(
                stage=stage,
                text=text,
                at=datetime.now(),
                elapsed_ms=int((now - self._started) * 1000),
            )
        )

    def accept(self, event: ProgressEvent) -> ProgressEvent:
        """**外面已经造好事件了**（旅游链的用例自己发 `ProgressEvent`）：
        记账 + 按节奏往出口发，节流和"发不出去也不带走答案"还是这一套。

        两种情况最后都落到这儿，是为了别有两份节流逻辑 —— 一份写紧了另一份写松了，
        "为什么这条发了那条没发"就得两个地方对着查。
        """
        # 先记：出口发不发都不影响后台能不能看见这一步
        self._events.append(event)
        if self._sink is None:
            return event
        now = time.monotonic()
        throttled = (
            event.stage != FAILED
            and self._last_sent is not None
            and now - self._last_sent < self._min_interval
        )
        if throttled:
            return event
        self._last_sent = now
        try:
            self._sink.emit(event)
        except Exception as error:  # noqa: BLE001 —— 进度是旁路，不许带走答案
            print(
                f"[进度] 这条没发出去（不影响答案）：{type(error).__name__}：{error}",
                file=sys.stderr,
            )
        return event

    def as_sink(self) -> ProgressSink:
        """当"出口"用（给那些只认 `ProgressSink` 的用例 —— 现在只有旅游链：
        它自己造 `ProgressEvent`，但节流和记账还得走这里）。"""
        return _ReporterSink(self)

    def to_detail(self) -> list[dict[str, object]]:
        """`job_run.detail_json.progress`。没有事件时是空列表，不是缺字段。"""
        return [event.to_detail() for event in self._events]


class _ReporterSink:
    """把 `ProgressReporter` 伪装成一个出口。"""

    def __init__(self, reporter: ProgressReporter) -> None:
        self._reporter = reporter

    def emit(self, event: ProgressEvent) -> None:
        self._reporter.accept(event)


__all__ = ["MIN_INTERVAL", "ProgressReporter"]
