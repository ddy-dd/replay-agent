# src/application/dtos/profile_result.py
"""画像刷新/查询的返回结构。

为什么要专门写 DTO 而不是直接返回实体：刷新这件事有"进度"（还剩几个片段没分析、
本轮花了多少次模型调用），这些是执行过程的信息，不属于画像本身。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.user_profile import UserProfile


@dataclass(frozen=True)
class ContactRefreshResult:
    """一个联系人的刷新结果。"""

    session_id: str
    display_name: str
    is_group: bool = False

    episodes_total: int = 0        # 已闭合的片段总数（可分析的总盘子）
    episodes_analyzed: int = 0     # 本轮新分析了几个
    episodes_failed: int = 0       # 模型调用失败、留待下轮重试
    episodes_remaining: int = 0    # 还有几个没分析（欠账）

    messages_total: int = 0
    messages_analyzed: int = 0     # 本轮送进模型的片段覆盖了多少条消息
    facts_saved: int = 0           # 本轮新增事实
    facts_forgotten: int = 0       # 本轮清掉的旧事实（重抽同一段对话时顶掉的）
    facts_total: int = 0           # 该联系人累计事实

    # 这一轮有没有真的调模型重写这张卡。事实可能抽了但卡还没到重渲的时候
    # （daily 按 7 天一次攒着），所以"分析了几段"和"重渲了几张"是两个数。
    profile_rendered: bool = False
    profile_version: int = 0
    profile: ContactProfile | None = None
    warnings: tuple[str, ...] = ()
    skipped_reason: str = ""       # 非空表示这个会话不适合做画像，直接跳过了

    @property
    def backlog(self) -> int:
        """还欠多少片段没分析 —— 回填历史时这个数会分几轮消化掉。"""
        return self.episodes_remaining

    @property
    def skipped(self) -> bool:
        return bool(self.skipped_reason)

    @property
    def ok(self) -> bool:
        return self.profile is not None


@dataclass(frozen=True)
class ProfileRefreshResult:
    """一轮刷新（可能刷了多个联系人）的总账。"""

    results: tuple[ContactRefreshResult, ...] = ()
    # 这一轮真正去拉过消息的人数和其中失败的人数。**两个数分开数**：
    # "没拉到新消息"（成功，只是水位线之后没有）和"拉失败了"是两回事。
    sync_attempted: int = 0
    sync_failed: int = 0

    @property
    def sync_all_failed(self) -> bool:
        """去拉了的人**一个都没拉成** —— 网关没登录 / 一直超时。

        这时候画像是在旧记录上刷出来的，不能当"这轮没事"报 0。
        """
        return self.sync_attempted > 0 and self.sync_failed == self.sync_attempted

    @property
    def contacts_refreshed(self) -> int:
        return sum(1 for r in self.results if r.ok)

    @property
    def episodes_analyzed(self) -> int:
        return sum(r.episodes_analyzed for r in self.results)

    @property
    def episodes_failed(self) -> int:
        """本轮模型调用失败的片段数。**全灭**和**偶发一次**是两回事，
        调用方（定时任务）靠这个数分辨"模型这条路不通"和"网络抖了一下"。"""
        return sum(r.episodes_failed for r in self.results)

    @property
    def facts_saved(self) -> int:
        return sum(r.facts_saved for r in self.results)

    @property
    def facts_forgotten(self) -> int:
        return sum(r.facts_forgotten for r in self.results)

    @property
    def facts_changed(self) -> bool:
        """这一轮事实有没有变（新增，或重抽时顶掉旧的）。

        画像卡上模型写的那些字（基本事实、场景描述、态度）只从事实来 ——
        事实没变，重渲一遍只会得到一张意思相同、措辞不同的卡。所以这是
        "要不要再花一次渲染调用"的唯一判据。
        """
        return any(r.facts_saved or r.facts_forgotten for r in self.results)

    @property
    def profiles_rendered(self) -> int:
        """这一轮真的重渲了几张关系卡（不等于刷了几个人 —— 没到日子的会沿用上一版）。"""
        return sum(1 for r in self.results if r.profile_rendered)

    @property
    def backlog(self) -> int:
        return sum(r.episodes_remaining for r in self.results)

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(w for r in self.results for w in r.warnings)

    @property
    def ok(self) -> bool:
        return bool(self.results)


@dataclass(frozen=True)
class UserRefreshResult:
    """全局用户画像的刷新结果。"""

    contacts_analyzed: int = 0
    facts_used: int = 0
    style_messages: int = 0
    profile_version: int = 0
    profile: UserProfile | None = None
    # 这一轮有没有真的写出新版本。False 有两种：模型这轮没写出来（保留上一版），
    # 或者写出来了但和上一版一模一样（不涨版本）。
    rendered: bool = False
    warnings: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.profile is not None
