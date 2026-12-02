# src/domain/services/analysis_scope.py
"""分析范围与 agent 边界 —— 一次对话，分析的是"谁"，以及**谁能进模型**。

三件事，分开说：

**一、分析对象是谁。** 一对一会话好办：整个会话就是对面那一个人。
群聊不一样：会话里是一群人，值得建画像的是**群友**。所以群友也是联系人，
但是**群聊联系人** —— 身份、键、可靠性都不一样，见 `domain/entities/contact_ref.py`。

**二、群聊按人分析还没做。** 不是做不了，是有两个前提没解决：

1. **成本**。"群里一直聊天"就意味着持续产出新片段，N 个群友 × M 个片段，
   模型调用量没有上界。将来必须同时有准入条件（只分析跟我有来有回的群友，
   而不是每个发过言的）和预算（单群单轮几个群友、每人几个片段）。
2. **归因**。群消息要按发言人拆开再配对，否则"我回的这句是回谁的"根本不知道。
   而且群成员得先过"是不是人"——实测群里就有每天定时推早报的机器人。

所以现在：群聊联系人这个**模型**建好了（能表示、能标识、不串味），
但**不做分析**。硬拿群会话当"一个联系人"抽事实，会把几个人的事记到同一个名字下，
产出一张看上去完整、其实是错的画像 —— 那比没有画像更坏。

**三、群聊会话永远不推给 agent。** 就算以后群聊联系人建了画像，
"我该怎么回复"这条链也只认一对一 —— 群里多个人混着说，推过去既贵又容易张冠李戴。
这条边界写在 `agent_visibility()` 里，是**规则**，不是注释。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.domain.entities.chat_session import ChatSession
from src.domain.entities.contact_ref import ContactScope, contact_scope


def analysis_scope(session: ChatSession) -> ContactScope:
    """这个会话该按什么粒度分析。

    一对一是 `DIRECT`（会话即联系人）；群聊是 `GROUP`（该按群友拆，**尚未实现**）。
    """
    return contact_scope(session)


# ---------------------------------------------------------------- agent 边界

class AgentVisibility(str, Enum):
    """会话内容能不能进 agent（"我该怎么回复"那条链）。"""

    VISIBLE = "visible"        # 一对一：可以进
    LOCAL_ONLY = "local_only"  # 群聊：只在本地，永不推给 agent


def agent_visibility(session: ChatSession) -> AgentVisibility:
    """群聊会话永不推给 agent —— 这是**单向**的规则。

    注意别把两件事搞混：群聊联系人的模型是建好的（见 contact_ref.py），
    那说的是"我们怎么理解群里的人"；这里说的是"什么东西可以被送出去"。
    """
    return (
        AgentVisibility.LOCAL_ONLY
        if session.is_group
        else AgentVisibility.VISIBLE
    )


def reaches_agent(session: ChatSession) -> bool:
    """这个会话的对话内容可不可以推给 agent。群聊一律不行。"""
    return agent_visibility(session) is AgentVisibility.VISIBLE


def local_only_reason(session: ChatSession) -> str | None:
    """不能推给 agent 的原因，能推就返回 None。"""
    if reaches_agent(session):
        return None
    return "群聊会话不推给 agent（群里多个人混着说，容易张冠李戴）"


# ---------------------------------------------------------------- 群聊预算

@dataclass(frozen=True)
class GroupAnalysisPolicy:
    """群聊按人分析的准入与预算。

    **字段是设计好的，功能没实现** —— 现在只有 `enabled=False` 这一种用法。
    留在这里是为了将来接线时有个明确的地方放这些数字，而不是散在用例里。
    """

    # 总开关。实现之前恒为 False。
    enabled: bool = False

    # 准入：只分析跟我有来有回的群友。群里一天几百条，全量分析必然失控，
    # 所以"谁值得建画像"要先筛一遍，而不是每个发过言的人都建。
    require_two_way_with_me: bool = True
    min_messages_per_member: int = 20    # 消息太少的群友不值得建画像
    skip_automated_members: bool = True  # 定时推早报的机器人不是人（实测群里就有）

    # 预算：单群单轮的上限。就算准入过了，也得有天花板。
    max_members_per_group: int = 10
    max_episodes_per_member: int = 3


DEFAULT_GROUP_POLICY = GroupAnalysisPolicy()


def group_analysis_unavailable_reason() -> str:
    """群聊按人分析还没做 —— 说清楚为什么跳过，以及这是"没做"而不是"做不了"。"""
    return (
        "群聊要按群友分别建画像，这个还没实现"
        "（群消息是多个人混着说的，硬当成一个「联系人」分析会把几个人的事记到一个名字下）；"
        "等以后按人拆开再做（见 domain/entities/contact_ref.py 与 analysis_scope.py）"
    )
