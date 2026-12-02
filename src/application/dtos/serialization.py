# src/application/dtos/serialization.py
"""时间戳和 json 的那一个写法 —— 全项目"存进库 / 发给页面"的格式都从这儿走。

**为什么单独一个文件**：这些函数原先长在 `payloads.py` 里，但那名字说的是
"画像的 payload 映射"，而时间戳/json 是**所有**表都在用的（消息、调用账、
任务流水、地图缓存、会话……17 个文件 import 它）。找"时间格式怎么写"的人
想不到去 payloads 里翻 —— 按它实际的职责分出来。

时间戳两档，各只有一个理由：

- 秒档 `2026-10-15 08:28:06`：给人看的、按天比的（画像、消息、底册）。
- 毫秒定宽档 `2026-10-15 08:28:06.900`：**拿来比大小的**（调用账的时间窗、任务
  流水的排序）—— SQLite 比的是字节，`.9` 和 `.900` 混着写，`".9" > ".500"` 会把
  晚的排到早的前面。定宽才有"字符串序 = 时间序"。
"""

from __future__ import annotations

import json
from datetime import datetime

SECONDS = "seconds"
MILLISECONDS = "milliseconds"


def dump_time(value: datetime | None, *, timespec: str = SECONDS) -> str | None:
    """写成库里的那个样子。None 原样是 None（"没有"和"1970"是两回事）。"""
    return value.isoformat(sep=" ", timespec=timespec) if value else None


def dump_ms(value: datetime) -> str:
    """毫秒定宽那一档。**调用账和任务流水专用** —— 它们要拿来比大小（见模块开头）。"""
    return value.isoformat(sep=" ", timespec=MILLISECONDS)


def now_text() -> str:
    """现在，写成秒档文本。仓储写 `created_at` / `updated_at` 都用它。

    `dump_time` 的返回是可空的（"没有"和"1970"要分开）；这里取当下，永远有值。
    """
    return dump_time(datetime.now()) or ""


def dump_json(data: object) -> str:
    """工具回给模型的那段 json —— **不转义中文**（模型读的是中文，`\\uXXXX` 只会变长）。

    几个工具各写一份 `_dump` 时连参数名都不完全一样；这里只收一处。
    """
    return json.dumps(data, ensure_ascii=False)


def load_time(value: object) -> datetime | None:
    """读回来。**读不出来就当没有** —— 一行坏时间不该让整张画像打不开。

    `value` 收 `object`：向量库的 payload 里可能是字符串、也可能是别的 json 类型；
    不在这里替调用方猜，转成字符串读不出来就返回 None。
    """
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


__all__ = [
    "MILLISECONDS",
    "SECONDS",
    "dump_json",
    "dump_ms",
    "dump_time",
    "load_time",
    "now_text",
]
