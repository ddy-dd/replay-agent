# src/application/dtos/chat_entry.py
"""入口无关的一句话：进来的是谁、从哪个通道来、回什么。

企业微信和 OpenClaw 是两种壳，里面跑的是同一条链。壳之间真正不同的只有三样：

- **是谁发的、发在哪个会话**：企业微信在回调帧里，OpenClaw 在 `reply_dispatch`
  的 `event.ctx` 里；
- **怎么回**：企业微信可以先 ACK 再流式补最终文，OpenClaw 用 block 回复补进度、
  用 final 回复发答案；
- **重投时拿什么认**：两端的 message id 各是各的，不能混着当同一个键用。

前两样收进 `InboundMessage` / `OutboundMessage`，让业务链不用知道外面是哪种壳。
`channel` 只用来记账、排错和分开看失败率，**不参与 reply/travel 的分流**；分流
是 `Dispatcher` 里 router 的事，不能靠入口名猜意图。

`chat_id` / `sender_id` 是**通道自己的 id**，不是命令里那个联系人。旅游会话以后用
`chat_id` 当 key，别拿 `sender_id` 或解析出来的 `contact` 混过去。
"""

from __future__ import annotations

from dataclasses import dataclass

CHANNEL_WECOM = "wecom"
CHANNEL_OPENCLAW = "openclaw"
CHANNEL_CLI = "cli"

# 一条出站消息的用途。现在两端都只发最终文，分出来是为了以后 ACK / 错误提示
# 走同一条出口时，记账和页面不用再猜。
OUT_FINAL = "final"
OUT_USAGE = "usage"
OUT_ERROR = "error"
# **不该发出去**：这条入站渠道不接（现在是群聊）。入口壳看到它就别发，
# 连"空消息"都别发 —— 空串在企微那边会是一个空气泡。
OUT_IGNORED = "ignored"


@dataclass(frozen=True)
class InboundMessage:
    """从某个入口收到的一句话，连同这条消息的元数据。"""

    channel: str
    text: str
    chat_id: str = ""
    sender_id: str = ""
    sender_name: str = ""
    message_id: str = ""
    is_group: bool = False

    @property
    def chat_key(self) -> str:
        """这一轮的状态按什么 key 存（聊天记录/行程/待答都用它）。

        **只在这里算一次**：以前 `travel_note` 用 `chat_id`、`handle_travel` 用
        `chat_id or sender_id`，客户端只给 `sender_id` 时两边看到的是两个 key ——
        行程写进去了，入口那一行却读不到。退到 `sender_id` 是给只有发送者 id 的
        入口（OpenClaw/桥）留的活路；两个都没有才返回空串。
        """
        return self.chat_id or self.sender_id


@dataclass(frozen=True)
class OutboundMessage:
    """业务链交回给入口的一段文字。

    入口只负责把 `text` 发出去；ACK、流式、切条这些是壳的差异，不回到这里。
    """

    text: str
    channel: str
    kind: str = OUT_FINAL
    reply_to: str = ""

    @classmethod
    def reply(
        cls, text: str, inbound: "InboundMessage", kind: str = OUT_FINAL
    ) -> "OutboundMessage":
        """回给这条入站消息 —— 六个入口壳原来各写了一份一模一样的 `_out`。

        带上 `channel` 和 `reply_to` 是记账/去重的需要；入口只认 `text` 发出去。
        """
        return cls(text=text, channel=inbound.channel, kind=kind, reply_to=inbound.message_id)


__all__ = [
    "CHANNEL_CLI",
    "CHANNEL_OPENCLAW",
    "CHANNEL_WECOM",
    "OUT_ERROR",
    "OUT_FINAL",
    "OUT_IGNORED",
    "OUT_USAGE",
    "InboundMessage",
    "OutboundMessage",
]
