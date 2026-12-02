# src/domain/services/session_scope.py
"""什么算"一个联系人会话"。

画像、回复建议这些功能只对**真人对话**有意义。微信里混着一堆不是人的会话：
公众号（`gh_` 开头）、文件传输助手、服务号占位、腾讯自家的通知号。它们只有
单向推送，给它们抽事实是白花钱，更要紧的是**会污染"我自己的画像"** ——
文件传输助手那几十条也是"我发的消息"，会被数进我的平均句长和口头禅里。

判定放领域层，而不是塞进某个适配器或某条 CLI：这是一条业务规则
（"跟谁聊天才算聊天"），换存储、换入口都不该重写一遍。

这些标记都是微信自己定的死特征，不看内容、不用猜：
判不出来的（比如名字奇怪但确实是人）一律**当联系人放行** ——
宁可多分析一个，也不要静默丢掉一个真人。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.domain.entities.chat_session import ChatSession

# 公众号 / 服务号：微信官方的会话 id 前缀
OFFICIAL_ACCOUNT_PREFIX = "gh_"

# 微信自带的系统会话（不是人）。键是会话 id，值是给人看的名字。
# `notifymessage`（服务通知）是照通讯录实测补上的：微信 `contacts` 把它列在
# 通讯录最前面，不挡住就会混进底册，将来被当成"一个我认识的人"。
SYSTEM_SESSION_NAMES = {
    "notifymessage": "服务通知",
    "filehelper": "文件传输助手",
    "weixin": "微信团队",
    "newsapp": "腾讯新闻",
    "fmessage": "朋友推荐消息",
    "medianote": "语音记事本",
    "floatbottle": "漂流瓶",
    "mphelper": "公众平台安全助手",
    "qmessage": "QQ 离线消息",
    "qqmail": "QQ 邮箱提醒",
    "tmessage": "企业微信",
    "brandsessionholder": "服务号占位",
    "brandservicesessionholder": "服务号占位",
}

# 群聊的会话 id 形如 12345678@chatroom。群聊**算**联系人会话（是跟人说话，
# 只是人多），要排除得单独说，不在这里管。
GROUP_SUFFIX = "@chatroom"


def non_person_reason(session_id: str) -> str | None:
    """**只看 id** 就能断定这不是一个真人：公众号 / 微信自带的系统会话。

    单拎出来是因为"不是人"这条规则有两个入口：会话（`sessions` 拉回来的）和
    通讯录条目（`contacts` 拉回来的，那里**只有一个 username**，没有 ChatSession）。
    两个入口必须是同一套答案 —— 否则同一个人会在一处被挡、在另一处放行。
    """
    if session_id.startswith(OFFICIAL_ACCOUNT_PREFIX):
        return "公众号/服务号"
    system_name = SYSTEM_SESSION_NAMES.get(session_id)
    if system_name is not None:
        return f"系统会话（{system_name}）"
    return None


def non_contact_reason(session: ChatSession) -> str | None:
    """不是真人联系人会话就返回原因；是联系人就返回 None。"""
    return non_person_reason(session.session_id)


def is_contact_session(session: ChatSession) -> bool:
    """这个会话值不值得分析。判不出来的当联系人放行。"""
    return non_contact_reason(session) is None


def partition_contacts(
    sessions: Sequence[ChatSession],
) -> tuple[list[ChatSession], list[tuple[ChatSession, str]]]:
    """拆成（联系人会话, [(被挡掉的会话, 原因)])。被挡掉的要报给用户，不能静默。"""
    kept: list[ChatSession] = []
    skipped: list[tuple[ChatSession, str]] = []
    for session in sessions:
        reason = non_contact_reason(session)
        if reason is None:
            kept.append(session)
        else:
            skipped.append((session, reason))
    return kept, skipped
