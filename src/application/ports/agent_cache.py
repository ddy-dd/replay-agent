# src/application/ports/agent_cache.py
"""子 Agent 结果的缓存 —— **只存"结论"，不存内部过程**（2026-10-24 你定的）。

    key = 谁在问（scope = chat_id） + 哪个子 Agent + 入参哈希

**它跟"断点续跑"不是一回事**：这里只存子 Agent 交回来的那段 json，不存它的 messages、
不存工具账本。所以子 Agent **仍然是无状态、不能暂停**的 —— 调度层在调它之前先查一下，
同样的入参就把它上次的结论直接拿回来，不再花那十几秒和二十次地图调用。

几条边界：

- **按 scope 隔离**：一个会话的行程不该被另一个会话命中（`scope` 就是 chat_id）。
- **失败不进缓存**：跟地图缓存一个口径 —— 一次抖动不该变成一个小时的错答案。
- **给主 Agent 看的"已完成清单"也在这儿**（`recent`）：你答复人机确认之后是**新起一轮**
  主 Agent，上一轮的上下文已经没了，得凭这份清单告诉它"这件事你已经拿到了，别重派"。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class AgentCacheEntry:
    """一条子 Agent 的结论。`payload` 是它原样交回来的那段 json。"""

    tool: str
    key: str
    payload: str
    digest: str = ""            # 给"已完成清单"用（摘要，别把整份行程塞进 prompt）
    scope: str = ""
    stored_at: datetime | None = None
    expires_at: datetime | None = None

    @property
    def age_minutes(self) -> int:
        if self.stored_at is None:
            return 0
        return max(int((datetime.now() - self.stored_at).total_seconds() // 60), 0)


@runtime_checkable
class AgentCache(Protocol):
    """子 Agent 的结论缓存（同一个会话、同一种工具、同一条问法不重复花钱）。

    实现见 `infrastructure/persistence/agent_cache_impl.py`（`SqliteAgentCache`）。
    """

    def get(self, *, scope: str, tool: str, key: str) -> AgentCacheEntry | None:
        """取一条。**过期的当没有**（跟地图缓存一个口径）。"""

    def put(self, entry: AgentCacheEntry, *, ttl_seconds: int) -> None:
        """存一条（同一个 scope+tool+key 覆盖写）。"""

    def recent(self, *, scope: str, limit: int = 5) -> list[AgentCacheEntry]:
        """这个会话**还没过期**的最近几条 —— 主 Agent 的"已完成清单"就是它。

        新的在前：一轮里派了旅游又派了查记忆，摆给模型看的顺序应该跟它当时看到的一致。
        """

    def clear(self, *, scope: str) -> int:
        """把一个会话的全清掉（用户说"重来"、或者会话过期时用）。返回删了几条。"""

    def purge(self, *, now: datetime | None = None) -> int:
        """清掉所有过期的行（顺手调一次，别让表只增不减）。"""


__all__ = ["AgentCache", "AgentCacheEntry"]
