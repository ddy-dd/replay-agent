# src/interfaces/views/progress.py
"""给命令行 / OpenClaw 桥用的进度出口：只写 stderr。

**stdout 只能有最终文字** —— OpenClaw 钩子把 stdout 当最后一条回复发到微信，
命令行用户也可能把 stdout 接进管道。进度写成 `[进度] …` 走 stderr：命令行不污染
管道；OpenClaw 插件认这个前缀，转成微信里的 block 回复。两者不抢同一个流。
"""

from __future__ import annotations

import sys

from src.application.dtos.progress import ProgressEvent


class StderrProgressSink:
    def emit(self, event: ProgressEvent) -> None:
        print(f"[进度] {event.text}", file=sys.stderr, flush=True)


__all__ = ["StderrProgressSink"]
