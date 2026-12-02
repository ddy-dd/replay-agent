# src/application/ports/rag_registry.py
"""RAG 登记处 —— 记一件本地状态：这个人的索引现在在哪一档。

**为什么要存状态**：判定本身是无状态的（"这一刻该做什么"），但
"该缩"和"已经缩过"是两回事 —— 不记状态，缩索引会被反复触发。

（原来还记一件"这个人对我们算老还是新"，因为准入门槛分两档。用户把它去掉了：
门槛对所有人一样，都是连热四周，所以那件状态没有用了 —— 见
`domain.services.rag_lifecycle` 开头那条要求。）
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.domain.services.rag_lifecycle import RagState


@runtime_checkable
class RagRegistry(Protocol):
    """RAG 的生命周期登记处（谁在索引里、到了哪一档）。

    实现见 `infrastructure/persistence/rag_registry_impl.py`（`JsonRagRegistry`）。
    """

    def state_of(self, session_id: str) -> RagState:
        """索引现在在哪一档。没登记过就是 OUT。"""

    def set_state(self, session_id: str, state: RagState) -> None:
        """推进状态。dry run 时不要调这个。"""

    def forget(self, session_id: str) -> None:
        """把已缩没的会话的状态回到 OUT（缩索引"缩没了"就是没进）。"""
