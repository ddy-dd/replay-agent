# src/application/dtos/rag_result.py
"""RAG 生命周期与检索的结果 DTO。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from src.application.dtos.sync_result import SyncResult
from src.domain.services.rag_lifecycle import HeatScale, HeatSnapshot


@dataclass(frozen=True)
class RagStatusRow:
    """一个人这一刻的热度 + 判定，供打印。"""

    snapshot: HeatSnapshot
    probe_pages: int = 0
    inspected_days: int = 0

    @property
    def session(self):  # pragma: no cover - 便利属性
        return self.snapshot.session_id


@dataclass(frozen=True)
class RagStatusResult:
    rows: tuple[RagStatusRow, ...]
    scale: HeatScale
    errors: tuple[tuple[str, str], ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class RagWeeklyReport:
    """每周那一轮的结果：这周拉进来多少、谁的状态动了。

    `moved` 的判据就是**真正落盘的那一条**（`decision.target is not 现在这个 state`，
    跟 `rag_heat._snapshot` 里写库前比的是同一件事）—— 报告不另立一套说法，
    否则"报告说动了、库没动"这种事没人看得出来。
    """

    sync: SyncResult
    status: RagStatusResult
    applied: bool = False
    # 同步这一步**整段没跑成**（拉会话列表就超时/没登录）时的原因。
    # 有值时 status 是空的 —— 网关都不通，再逐个去探只会把同样的超时重复几十遍。
    sync_error: str = ""

    @property
    def moved(self) -> tuple[RagStatusRow, ...]:
        return tuple(
            row
            for row in self.status.rows
            if row.snapshot.decision.target is not row.snapshot.state
        )


# ---------------------------------------------------------------- 检索

@dataclass(frozen=True)
class RetrievedReply:
    """检索到的一对"对方说 → 我回"。"""

    score: float
    stimulus: str          # 对方当时说的话
    response: str          # 我当时回的话（这就是要找的"合适的回复语句"）
    when: datetime
    episode_id: str


@dataclass(frozen=True)
class ReplyIndexStats:
    session_id: str
    messages: int = 0
    episodes: int = 0
    dyads: int = 0                 # 配成对的（对方说 + 我回）
    unpaired: int = 0              # 只有对方说、我没回的
    empty_vectors: int = 0         # 归一化后没有内容的（纯表情/纯占位符）
    indexed: int = 0               # 真正进索引的条数

    def describe(self) -> str:
        return (
            f"{self.messages} 条消息 → {self.episodes} 个片段 → {self.dyads} 对问答"
            f"（只有对方说、我没回的 {self.unpaired} 对，跳过；"
            f"纯表情/占位符没内容的 {self.empty_vectors} 条，跳过）"
            f" → 索引 {self.indexed} 条"
        )


@dataclass(frozen=True)
class RetrievalResult:
    session_id: str
    query: str
    stats: ReplyIndexStats
    hits: tuple[RetrievedReply, ...] = ()
    notes: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class MemoryIndexStats:
    """一次灌库（把事实embed进向量库）干了什么。"""

    session_id: str
    display_name: str = ""
    facts: int = 0                 # 这个人的事实一共多少条
    dropped: int = 0               # 删掉的旧索引（重建时就等于上次的条数）
    embedded: int = 0              # 真嵌进去的条数
    batches: int = 0               # 调了几次嵌入接口（一次最多 10 条）
    model: str = ""
    dimension: int = 0
    dry_run: bool = False          # 只算不写（--dry-run）

    def describe(self) -> str:
        head = f"{self.display_name or self.session_id}：{self.facts} 条事实"
        if self.dry_run:
            return f"{head}（dry run，没嵌入也没写库；要真灌就去掉 --dry-run）"
        return (
            f"{head} → 重建时删掉 {self.dropped} 条旧索引 → 嵌入 {self.embedded} 条"
            f"（{self.batches} 次调用，{self.dimension} 维 / {self.model}）"
        )
