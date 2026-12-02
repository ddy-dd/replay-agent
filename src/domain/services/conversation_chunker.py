# src/domain/services/conversation_chunker.py
"""会话级语义分块 —— 按静默间隔把消息流切成对话片段。

只输出**已闭合**的片段：最后一段只要还在 30 分钟静默窗口内，就说明新消息
随时会接上来，这时分析它既浪费钱、又会破坏幂等（片段内容变了，锚点却还在）。
所以未闭合的尾巴单独返回，等它闭合后下一轮再分析。

（第二个用途是第二步的"回复对"切分：同一个片段里，对方的连续发言 + 我的回复
构成一对 (stimulus, response)，那是检索的单元。）

**放在 domain**：它只做纯文本切分（只依赖实体），不碰库、不发请求。以前挂在
`infrastructure/rag/chunking/` 下，三个应用层用例反过来往上 import —— 方向是错的。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from src.domain.entities.chat_message import ChatMessage, SenderRole
from src.domain.entities.conversation_episode import ConversationEpisode

DEFAULT_GAP_MINUTES = 30      # 超过这个静默时长算新的一段对话
DEFAULT_MIN_CHARS = 8         # 太短的片段（单个表情之类）不值得花一次模型调用


def _make_episode(session_id: str, is_group: bool, messages: list[ChatMessage]) -> ConversationEpisode:
    """片段的锚点用「首条消息的时间」而不是「首条消息的 ID」。

    为什么：message_id 里编了正文哈希，而微信的语音转写是后到的 —— 一条语音今天只存成
    「[语音]」，你点开那个聊天之后它才变成「[语音] 转写文字」。如果锚点是首条消息的 ID，
    那么每次有转写补上，这个片段就会换一个 episode_id，"已经分析过"的记录对不上 →
    整段被重新分析一遍 → 同样的结论以不同的 fact_id 再记一次 → 支撑度虚高，
    画像看起来比它实际的证据更结实。这是会慢慢烂掉的那种 bug。

    时间锚点不受正文变化影响；片段之间至少隔 30 分钟，所以「会话 + 分钟」不会撞车。
    """
    return ConversationEpisode(
        episode_id=f"{session_id}::{messages[0].timestamp:%Y%m%d%H%M}",
        session_id=session_id,
        messages=tuple(messages),
        is_group=is_group,
    )


def split_episodes(
    messages: Sequence[ChatMessage],
    *,
    session_id: str,
    is_group: bool = False,
    gap_minutes: int = DEFAULT_GAP_MINUTES,
    min_chars: int = DEFAULT_MIN_CHARS,
    now: datetime | None = None,
) -> tuple[list[ConversationEpisode], ConversationEpisode | None]:
    """切成（已闭合片段, 未闭合尾巴）。messages 需按时间正序。"""
    if not messages:
        return [], None

    now = now or datetime.now()
    gap = timedelta(minutes=gap_minutes)

    groups: list[list[ChatMessage]] = []
    current: list[ChatMessage] = [messages[0]]
    for message in messages[1:]:
        if message.timestamp - current[-1].timestamp > gap:
            groups.append(current)
            current = [message]
        else:
            current.append(message)
    groups.append(current)

    episodes: list[ConversationEpisode] = []
    open_tail: ConversationEpisode | None = None
    for index, group in enumerate(groups):
        episode = _make_episode(session_id, is_group, group)
        is_last = index == len(groups) - 1
        if is_last and episode.end > now - gap:
            open_tail = episode       # 还在静默窗口内，等闭合
            continue
        if episode.text_length < min_chars:
            continue                  # 噪音片段，跳过
        episodes.append(episode)

    return episodes, open_tail


def select_dyads(episode: ConversationEpisode) -> list[tuple[tuple[ChatMessage, ...], tuple[ChatMessage, ...]]]:
    """把片段切成"对方连续发言 -> 我的回复"的回复对（第二步检索用）。

    这里先放在分块器里：切法跟片段是同一套逻辑，第二步直接复用。
    """
    dyads: list[tuple[tuple[ChatMessage, ...], tuple[ChatMessage, ...]]] = []
    pending: list[ChatMessage] = []
    for message in episode.messages:
        if message.sender_role is SenderRole.USER:
            if pending:
                dyads.append((tuple(pending), (message,)))
                pending = []
        else:
            pending.append(message)
    if pending:
        dyads.append((tuple(pending), ()))
    return dyads
