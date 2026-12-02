# src/application/ports/map_cache.py
"""地图调用的缓存端口。

**为什么要缓存**：高德按 key 限量（免费的更少），而一次行程会把同一段路问好几遍
（模型换个说法再查一次、修复那一轮又查一次）。缓存不是优化，是**别把额度花在
重复的问题上**。

**键里带日期**（plan §6.2）：营业时间会改、天气预报一天一变，同一条问法隔天
不该直接复用。代价是每天头一次都要真打一次 —— 这个代价是故意付的，比"今天
照抄昨天的下雨"便宜。

**只缓存成功的结果**：限流、超时、查不到都是"这一格现在坏了"，缓存下来会让一次
抖动变成一个月的错答案。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class MapCache(Protocol):
    """地图调用的本地缓存（同一问法不重复花高德的钱）。

    实现见 `infrastructure/persistence/map_cache_impl.py`（`SqliteMapCache`）。
    """

    def get(self, store: str, key: str) -> str | None:
        """取一条。**过期的就当没有**（顺手不留着）—— 调用方不用自己比时间。"""

    def put(self, store: str, key: str, value: str, *, ttl_seconds: int) -> None:
        """存一条。同一个 (store, key) 覆盖写，不追加。"""

    def purge(self, *, now=None) -> int:
        """清掉过期行，返回删了几条。CLI 收尾时顺手调一次。"""

    def count(self) -> int:
        """现在库里有多少条（后台/命令行看规模用）。"""


__all__ = ["MapCache"]
