# src/domain/entities/conversation_episode.py
"""对话片段（episode）—— 分析的最小单元。

为什么按片段而不是按单条消息分析：一句话看不出"场景"和"态度"，
一段连续对话才能看出"TA 在求助"还是"TA 在吐槽"、"我陪聊了 20 分钟"
还是"我三句话打发了"。片段也是幂等锚点：同一个片段只分析一次。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from src.domain.entities.chat_message import ChatMessage, SenderRole


@dataclass(frozen=True)
class ConversationEpisode:
    """一段连续的对话（中间没有超过 gap 的静默）。"""

    # 锚定**首条消息的时间**（不是 message_id），见 chunker 的 _make_episode：
    # message_id 里编了正文哈希，语音转写一到就会变，锚点跟着漂。
    episode_id: str
    session_id: str
    messages: tuple[ChatMessage, ...]
    is_group: bool = False

    @property
    def start(self) -> datetime:
        return self.messages[0].timestamp

    @property
    def end(self) -> datetime:
        return self.messages[-1].timestamp

    @property
    def message_ids(self) -> tuple[str, ...]:
        return tuple(m.message_id for m in self.messages)

    @property
    def my_messages(self) -> tuple[ChatMessage, ...]:
        return tuple(m for m in self.messages if m.sender_role is SenderRole.USER)

    @property
    def their_messages(self) -> tuple[ChatMessage, ...]:
        return tuple(m for m in self.messages if m.sender_role is not SenderRole.USER)

    def _label(self, message: ChatMessage) -> str:
        if message.sender_role is SenderRole.USER:
            return "我"
        if message.sender_name:
            return message.sender_name
        return "群成员" if self.is_group else "对方"

    def render(
        self, *, per_message_chars: int = 200, max_chars: int = 6000, with_ids: bool = False
    ) -> str:
        """渲染成给 LLM 看的文本，超长就掐头去尾留中间。

        `with_ids=True` 时每行前面带上 `m7` 这样的行号 —— 抽事实那一步要让模型
        **指名"这条结论是哪几行撑的"**（存进 `profile_fact.quote_ids`），没有编号
        它就只能说个大概。编号按**原始位置**给（1 开始），所以中间被省略时，
        前后两段的编号仍然对得上原文。
        """
        lines = []
        for index, message in enumerate(self.messages, start=1):
            text = " ".join(message.content.split())
            if len(text) > per_message_chars:
                text = text[:per_message_chars] + "…"
            mark = f"m{index} " if with_ids else ""
            lines.append(
                f"{mark}[{message.timestamp:%m-%d %H:%M}] {self._label(message)}: {text}"
            )

        body = "\n".join(lines)
        if len(body) <= max_chars:
            return body

        # 太长：留开头几行 + 结尾若干行（结尾才是这一段最要紧的）
        head = lines[:4]
        tail, total = [], sum(len(x) + 1 for x in head)
        for line in reversed(lines[4:]):
            if total + len(line) + 1 > max_chars:
                break
            tail.append(line)
            total += len(line) + 1
        tail.reverse()
        omitted = len(lines) - len(head) - len(tail)
        return "\n".join(head + [f"…（省略中间 {omitted} 条）"] + tail)

    @property
    def text_length(self) -> int:
        return sum(len(m.content) for m in self.messages)

    def content_fingerprint(self) -> str:
        """这一段"正文"的指纹 —— 条数、锚点都没变时，用它认出**正文被换过**。

        典型场景是语音转写：占位符「[语音]」过几天变成「[语音] 转写文字」。
        `episode_id` 锚在首条消息的时间上、条数也没变，光看那两样会以为这段
        分析过了；可模型当时只看到「[语音]」，等于这段内容从没被读过。
        把 message_id 和正文一起编进来（message_id 里本来就编了正文哈希，这里
        再带上正文，将来 id 规则变了也不会漏）。
        """
        raw = "\x1e".join(
            f"{m.message_id}\x1f{m.content}" for m in self.messages
        )
        return hashlib.sha1(raw.encode()).hexdigest()
