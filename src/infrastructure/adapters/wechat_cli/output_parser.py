# src/infrastructure/adapters/wechat_cli/output_parser.py
"""wechat-cli 输出解析 —— 把 CLI 的输出还原成领域实体。

sessions / contacts 命令直接返回结构化 JSON（前者是 chat/username/is_group/unread…，
后者是 username/nick_name/remark），history 命令返回的却是渲染好的可读行，格式为::

    [2026-10-13 19:05] 发送人: 正文          # 有发送人
    [2026-10-13 19:05] 正文                  # 没有发送人（系统消息等）
    [2026-10-13 19:04] 这个你咋不看\\n  ↳ 回复 张三: 被引用的内容   # 引用回复

所以这里的主要工作是把这些行反解析回 ChatMessage。

正文里的类型标签（[图片]/[链接]/[表情]…）是 wechat-cli 自己贴的，
解析时保留在 content 里，同时映射成 MessageContentType；
没有对应枚举的类型（语音/视频/通话/系统…）统一落到 MIXED，
标签本身仍留在 content 和 raw_content 里，信息不丢。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from datetime import datetime

from src.application.dtos.history_page import HistoryPage
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.domain.entities.chat_message import (
    ChatMessage,
    MessageContentType,
    SenderRole,
)
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.known_contact import KnownContact

# wechat-cli 里代表「本人」的固定标签（core/contacts.display_name_for_username）
SELF_SENDER_LABEL = "me"

# [2026-10-13 19:05] 正文…（正文可能含换行，用 DOTALL）
_LINE_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\]\s?(.*)$", re.DOTALL)
_TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")

# 引用回复的标记，wechat-cli 里是 '\n  ↳ 回复 张三: xxx'
_QUOTE_MARK = "\n  ↳ 回复"

# 正文前缀标签 -> 领域内容类型（未列出的标签统一按 MIXED 处理）
_TAG_TYPES: dict[str, MessageContentType] = {
    "[图片]": MessageContentType.IMAGE,
    "[表情]": MessageContentType.EMOJI,
    "[链接/文件]": MessageContentType.LINK,
    "[链接]": MessageContentType.LINK,
    "[文件]": MessageContentType.FILE,
}
# 能识别但不是上面几类的标签：语音/视频/通话/小程序/合并转发… 都算 MIXED
_MIXED_TAGS = (
    "[视频]",
    "[位置]",
    "[通话]",
    "[系统]",
    "[撤回]",
    "[小程序]",
    "[聊天记录]",
    "[动画表情]",
    "[名片]",
    "[群公告]",
    "[红包]",
    "[转账]",
)
# 长标签优先匹配，避免 '[链接]' 抢走 '[链接/文件]'
_TAG_ORDER = tuple(sorted(_TAG_TYPES, key=len, reverse=True))

# 语音标签单独拎出来：它后面可能跟着微信转写出来的文字，要区别对待
_VOICE_TAG = "[语音]"


class OutputFormatError(WeChatGatewayError, ValueError):
    """wechat-cli 输出不符合预期（版本不匹配，或报错信息混进了 stdout）。"""


# ---- 工具 ----


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _from_timestamp(ts: int) -> datetime:
    """wechat-cli 用的是本地时间戳，这里也返回本地时间（naive）。"""
    return datetime.fromtimestamp(ts)


def _parse_time(text: str) -> datetime:
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise OutputFormatError(f"无法解析时间: {text!r}")


def make_message_id(
    session_id: str,
    timestamp: datetime,
    sender_name: str,
    content: str,
    seq: int = 0,
) -> str:
    """生成稳定的消息 ID：会话ID + 时间戳 + 发送人&正文哈希（+同分钟重号序号）。

    wechat-cli 只给到分钟精度，同一分钟同一人可能发多条，用 seq 区分。
    把 content 编进哈希，是为了**内容变了就认成新的一条** —— 语音的转写是后到的，
    「[语音]」过几天变成「[语音] 转写文字」，靠这一点才能走"插新行 + 删旧占位行"。

    `seq` 是**本页内的出现次序**，所以它对页边界敏感：同一组重复消息被 `--offset`
    从中间切开时，两页会各自把第一条编成 seq=0，重号 → 去重时被吞掉。
    取数一律"一次要够、不翻页"就是这个原因（见 `use_cases/message_sync.py`）。
    """
    digest = hashlib.sha1(f"{sender_name}\x1f{content}".encode()).hexdigest()[:8]
    base = f"{session_id}::{timestamp.strftime('%Y%m%d%H%M%S')}::{digest}"
    return f"{base}::{seq}" if seq else base


# ---- 正文解析 ----


def _sender_candidates(display_name: str, known_senders) -> tuple[str, ...]:
    """可用于匹配的正发送人集合，长的在前（避免 'A' 抢走 'A: B' 这种名字）。"""
    names = {SELF_SENDER_LABEL, display_name}
    names.update(n for n in known_senders if n)
    names.discard("")
    return tuple(sorted(names, key=len, reverse=True))


def _split_sender(rest: str, known_senders: tuple[str, ...]) -> tuple[str, str]:
    """把 `发送人: 正文` 拆开。

    只有前缀命中「已知发送人」才认定为发送人 —— 否则 `注意: 明天开会`
    这类正文会被误判成发送人。命中不了时宁可只留正文，也不猜。
    """
    for name in known_senders:
        if not rest.startswith(name):
            continue
        tail = rest[len(name):]
        if tail.startswith(": "):
            return name, tail[2:]
        if tail[:1] in (":", "："):
            return name, tail[1:].lstrip()
    return "", rest


def _split_quote(text: str) -> tuple[str, str | None]:
    """拆出引用回复：返回（本条正文, 被引用内容）。

    标记后面可能是 `张三: 被引用内容`，也可能直接是 `: 被引用内容`。
    这里只去掉那个冒号 —— 引用人名字保留在 reply_to 里（wechat-cli 给的
    就是原始昵称，不一定是已知发送人），信息不丢也不会时有时无。
    """
    idx = text.find(_QUOTE_MARK)
    if idx < 0:
        return text, None
    content = text[:idx].strip()
    quoted = text[idx + len(_QUOTE_MARK):].strip()
    if quoted.startswith(": "):
        quoted = quoted[2:].lstrip()
    elif quoted.startswith("："):
        quoted = quoted[1:].lstrip()
    return content, quoted or None


def detect_content_type(content: str, reply_to: str | None = None) -> MessageContentType:
    """按正文前缀标签判断内容类型。"""
    if reply_to is not None:
        return MessageContentType.QUOTE
    # 「[语音] 转写文字」：微信开了语音自动转文字后，wechat-cli 会把转写结果接在标签后面
    # （core/messages.py 的 _extract_voice_text）。这种是**能读的内容**，不能跟
    # 光秃秃的「[语音]」一样算成"看不见的消息" —— 否则会把对方的语音判成 TA 话少。
    if content.startswith(_VOICE_TAG):
        return (
            MessageContentType.VOICE
            if content[len(_VOICE_TAG):].strip()
            else MessageContentType.MIXED
        )
    for tag in _TAG_ORDER:
        if content.startswith(tag):
            return _TAG_TYPES[tag]
    for tag in _MIXED_TAGS:
        if content.startswith(tag):
            return MessageContentType.MIXED
    return MessageContentType.TEXT


def detect_sender_role(sender_name: str, is_group: bool) -> SenderRole:
    """发送人角色：本人 / 群成员 / 一对一联系人。"""
    if sender_name == SELF_SENDER_LABEL:
        return SenderRole.USER
    return SenderRole.MEMBER if is_group else SenderRole.CONTACT


# ---- 单条消息 ----


def parse_message_line(
    line: str,
    *,
    session_id: str,
    display_name: str,
    is_group: bool,
    known_senders: tuple[str, ...] = (),
) -> ChatMessage | None:
    """把一行 history 文本解析成 ChatMessage；解析不了返回 None。"""
    match = _LINE_RE.match(line)
    if not match:
        return None
    try:
        timestamp = _parse_time(match.group(1))
    except OutputFormatError:
        return None

    candidates = _sender_candidates(display_name, known_senders)
    sender_name, text = _split_sender(match.group(2), candidates)
    content, reply_to = _split_quote(text)

    return ChatMessage(
        message_id=make_message_id(session_id, timestamp, sender_name, content),
        session_id=session_id,
        sender_name=sender_name,
        sender_role=detect_sender_role(sender_name, is_group),
        content=content,
        content_type=detect_content_type(content, reply_to),
        timestamp=timestamp,
        reply_to=reply_to,
        raw_content=line,
    )


# ---- 批量解析 ----


def parse_contacts(payload: object) -> list[KnownContact]:
    """解析 `wechat-cli contacts --format json` 的输出。

    实测就是一段扁平数组，每项 `{username, nick_name, remark}` —— **没有类型字段**，
    "这是不是个人"只能靠 `username` 的形状判断，那一步在领域层（session_scope）。

    只填身份三件套：底册里的其余字段（首次见到、聊没聊过）是底册自己的账，
    由仓储维护，适配器不该编。
    """
    if not isinstance(payload, list):
        raise OutputFormatError(f"联系人列表应为 JSON 数组，实际是 {type(payload).__name__}")

    contacts: list[KnownContact] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        username = str(item.get("username") or "").strip()
        if not username:
            continue
        contacts.append(
            KnownContact(
                username=username,
                nick_name=str(item.get("nick_name") or "").strip(),
                remark=str(item.get("remark") or "").strip(),
            )
        )
    return contacts


def parse_sessions(payload: object) -> list[ChatSession]:
    """解析 `wechat-cli sessions --format json` 的输出。"""
    if not isinstance(payload, list):
        raise OutputFormatError(f"会话列表应为 JSON 数组，实际是 {type(payload).__name__}")

    sessions: list[ChatSession] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        username = str(item.get("username") or "").strip()
        if not username:
            continue
        sessions.append(
            ChatSession(
                session_id=username,
                display_name=str(item.get("chat") or username),
                is_group=bool(item.get("is_group")),
                unread_count=_as_int(item.get("unread")),
                last_message_preview=str(item.get("last_message") or ""),
                last_message_type=str(item.get("msg_type") or ""),
                last_message_time=_from_timestamp(_as_int(item.get("timestamp"))),
            )
        )
    return sessions


def parse_history(payload: object, known_senders: tuple[str, ...] = ()) -> HistoryPage:
    """解析 `wechat-cli history <chat> --format json` 的输出。

    known_senders 传群成员显示名（见适配器），一对一传空即可 ——
    会话显示名和 'me' 会自动加进匹配集合。
    """
    if not isinstance(payload, dict):
        raise OutputFormatError(f"history 结果应为 JSON 对象，实际是 {type(payload).__name__}")
    raw_messages = payload.get("messages")
    if not isinstance(raw_messages, list):
        # **不能拿"没有 messages 键"当"这人一条消息都没有"**（2026-11-01）：
        # CLI 改版把键改名 / 包了一层时，这里会安静地返回一个空页，上游看到的是
        # "没有消息"——而 `fetch_last_message_time` 拿到空页会返回 None，被
        # `contact_book` 记成"从没聊过"，这个人就永久不进画像名单了。
        # 格式不对就明说，让上层按"没结论 / 下轮重试"处理。
        raise OutputFormatError(
            f"history 结果里没有 messages 数组（实际是 {type(raw_messages).__name__}）"
        )

    session_id = str(payload.get("username") or "").strip()
    display_name = str(payload.get("chat") or session_id)
    is_group = bool(payload.get("is_group"))

    candidates = _sender_candidates(display_name, known_senders)
    messages: list[ChatMessage] = []
    unparsed: list[str] = []
    # 同一分钟同一人同一内容可能重复出现（连发两条一样的），用序号区分
    seen: dict[str, int] = {}

    for raw in payload.get("messages") or ():
        line = str(raw)
        message = parse_message_line(
            line,
            session_id=session_id,
            display_name=display_name,
            is_group=is_group,
            known_senders=known_senders,
        )
        if message is None:
            unparsed.append(line)
            continue
        seq = seen.get(message.message_id, 0)
        seen[message.message_id] = seq + 1
        if seq:
            message = replace(
                message,
                message_id=make_message_id(
                    session_id, message.timestamp, message.sender_name, message.content, seq
                ),
            )
        messages.append(message)

    failures = tuple(str(f) for f in (payload.get("failures") or ()))
    return HistoryPage(
        session_id=session_id,
        display_name=display_name,
        is_group=is_group,
        messages=tuple(messages),
        failures=failures,
        unparsed=tuple(unparsed),
    )
