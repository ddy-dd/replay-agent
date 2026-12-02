# src/application/ports/progress.py
"""进度往哪儿发 —— 出口实现它，业务链只认这个口。

- 企业微信：`reply_stream` 发一条 `finish=False` 的进度；
- 命令行 / OpenClaw 桥：写 stderr（stdout 只留最终文字）；OpenClaw 插件把
  `[进度] …` 转成微信里的 block 回复；
- 后台：同时记进 `job_run.detail_json.progress`，不依赖出口。

**发送失败不许影响答案**：实现里自己吞掉异常、打一行日志。业务链不会因为它挂了
就少给最终答案。
"""

from __future__ import annotations

from typing import Protocol

from src.application.dtos.progress import ProgressEvent


class ProgressSink(Protocol):
    """进度出口（业务链只知道 `emit`，不知道往哪儿发）。

    实现见：
    - `interfaces/views/progress.py`（`StderrProgressSink`，命令行 / OpenClaw 桥）
    - `interfaces/wecom/bot_service.py`（`WecomProgressSink`，企业微信长连接）
    """

    def emit(self, event: ProgressEvent) -> None: ...


__all__ = ["ProgressSink"]
