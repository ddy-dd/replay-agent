# src/domain/entities/chat_message.py
"""一条聊天消息 —— 谁、在哪、什么时候、说了什么。

`content` 是**归一化之后**的正文（语音转写、链接标题都可能已经拼进来），
`content_type` 说明它原本是什么；`raw_content` 只在排查时用，平时不读。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class MessageContentType(str, Enum):
    TEXT = "text"          # 纯文本
    LINK = "link"          # 链接
    IMAGE = "image"        # 图片
    EMOJI = "emoji"        # 表情
    FILE = "file"          # 文件
    QUOTE = "quote"        # 引用回复
    VOICE = "voice"        # 语音（带微信自动转写的文字，内容可读）
    MIXED = "mixed"        # 混合类型


class SenderRole(str, Enum):
    USER = "user"          # 用户本人（me）
    CONTACT = "contact"    # 对方联系人
    MEMBER = "member"      # 群成员（群聊场景）


@dataclass(frozen=True)
class ChatMessage:
    """聊天消息领域实体。"""

    message_id: str         # 消息唯一ID（会话ID+时间戳+发送人哈希生成）
    session_id: str         # 所属会话ID
    sender_name: str        # 发送人显示名称
    sender_role: SenderRole  # 发送人角色
    content: str            # 消息正文（语义归一化后）
    content_type: MessageContentType  # 消息类型
    timestamp: datetime     # 消息时间
    reply_to: str | None = None      # 被引用消息的标识（引用场景）
    raw_content: str | None = None   # 原始内容（可选，用于排查）
