# src/application/use_cases/run_record.py
"""任务流水的记账帮手 —— 起点、终点、炸了也要留一行；外加各入口的 `kind` 名。

`job_run` 那一行的规矩写在 `application/ports/job_run_log.py` 里（先落开始、跑完再补
结尾、没跑到结尾就留一行 NULL）。这里只做两件事：

1. **记账是旁路**：写不进去就吭一声，不带崩这一轮任务 —— 宁可丢一行账，不可丢一轮
   活儿（跟调用账同一个规矩）。
2. 说清楚"终点 = 起点 + 真跑掉的时间"这一条：起点可能是调用方指定的（测试里就是），
   耗时不该因为起点是编的就跟着变成假的。

**放这儿、不放 `interfaces/stacks`**：每个栈文件和每个入口壳（bot / cli /
wecom）都要用它。放在某个栈里，别的栈就得反过来 import 同层兄弟 ——
共用件只能往下放，不能横向借。

`job_run.kind` 的名字也收在这一处：它是入口名，不是哪条链的私产；后台按它筛，
入口按它写，两边不该各留一份字符串。
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from src.application.ports.job_run_log import JobRunLog

# job_run.kind：一个入口一个名字。写流水和后台筛选读的是同一组常量，
# 免得一端改名、另一端还在按旧字符串数。
DAILY_RUN_KIND = "daily"
REPLY_RUN_KIND = "reply"
EVAL_RUN_KIND = "eval"
PROFILE_RUN_KIND = "profile"
WEEKLY_RUN_KIND = "weekly"
TRAVEL_RUN_KIND = "travel"
MEMORY_RUN_KIND = "memory"
CHAT_RUN_KIND = "chat"
AGENT_RUN_KIND = "agent"


def start_run(
    ledger: JobRunLog | None, kind: str, *, at: datetime | None = None
) -> int | None:
    """落一行"开始了"，拿到它的 id。

    落不下去（或者压根没接记账）就返回 None，后面的结尾也就跟着跳过 —— 没有起点
    的那一行，补上结尾也拼不出"跑了多久"。
    """
    if ledger is None:
        return None
    try:
        return ledger.start(kind, at=at)
    except Exception as e:  # noqa: BLE001 —— 见模块开头：记账绝不能让任务挂掉
        print(f"[记账失败] 这轮任务没记上开始：{e}", file=sys.stderr)
        return None


def finish_run(
    ledger: JobRunLog | None,
    run_id: int | None,
    kind: str,
    *,
    at: datetime,
    error: str = "",
    detail: Mapping[str, Any] | None = None,
) -> None:
    """补上结尾。`kind` 只为把话说全（提示里看得出是哪一轮），不写进库里。

    `at` 是**这一轮真正的终点**，由调用方算好：日常任务是「起点 + 真跑掉的秒数」
    （起点可能是调用方指定的，见模块开头），命令行那两条就是此刻。
    """
    if ledger is None or run_id is None:
        return
    try:
        ledger.finish(run_id, at=at, error=error, detail=detail)
    except Exception as e:  # noqa: BLE001
        print(f"[记账失败] {kind} 这轮没记上结尾：{e}", file=sys.stderr)


__all__ = [
    "AGENT_RUN_KIND",
    "CHAT_RUN_KIND",
    "DAILY_RUN_KIND",
    "EVAL_RUN_KIND",
    "MEMORY_RUN_KIND",
    "PROFILE_RUN_KIND",
    "REPLY_RUN_KIND",
    "TRAVEL_RUN_KIND",
    "WEEKLY_RUN_KIND",
    "finish_run",
    "start_run",
]
