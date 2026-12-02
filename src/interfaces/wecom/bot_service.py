# src/interfaces/wecom/bot_service.py
"""真的企业微信入口：长连接一直在，用户在机器人单聊里发一句话，我们回一段。

用的是官方 `wecom-aibot-python-sdk`（PyPI: `wecom-aibot-python-sdk`），不是自己
手搓 WebSocket —— 认证帧、心跳、断线重连都在它里面。我们只做两件事：

    收到 message.text  ->  先回一句「收到，正在想…」-> 跑回复链 -> 补上最终结果

**回复链是阻塞的**（wechat-cli、嵌入、模型都是同步 HTTP），而且最慢能到几分钟，
直接扔在事件循环里会把心跳也堵死 —— 所以用 `asyncio.to_thread` 丢到线程里跑，
每次回答现开一个 `ReplyStack`（SQLite 连接不跨线程共用）。

**只有文本消息。** 图片/语音/文件这一版不处理：发一句话问「帮我回复 小红」才是
这个入口的用法，别的类型静默忽略（企业微信里用户看不到"已忽略"，但也不会收到
一句莫名其妙的回复）。
"""

from __future__ import annotations

import asyncio
import sys
from collections import deque
from typing import Any

from aibot import WSClient, WSClientOptions, generate_req_id

from src.application.dtos.chat_entry import CHANNEL_WECOM, InboundMessage
from src.application.dtos.progress import ProgressEvent
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.infrastructure.config import AppConfig
from src.interfaces.bot.dispatcher import Dispatcher
from src.interfaces.bot.router_factory import build_command_router
from src.interfaces.stacks.agent import build_agent_stack, clear_agent_pending
from src.interfaces.stacks.chat import build_chat_stack
from src.interfaces.stacks.memory import build_memory_stack
from src.interfaces.stacks.reply import build_reply_stack
from src.interfaces.stacks.travel import build_travel_stack, travel_note

# 模型可能要跑十几秒到几分钟。先让用户看到"收到了"，不然他会以为机器人没反应
# 又发一遍 —— 于是同一句话会答两遍、花两次钱。
ACK = "收到，正在想…"

WELCOME = (
    "我是回复助手。这样问我：\n"
    "  帮我回复 小红 关于 借钱\n"
    "（后半截可以省：帮我回复 小红）"
)


def text_of(frame: dict[str, Any]) -> str:
    """从 `message.text` 的帧里取出那句话。取不到就是空串。"""
    body = frame.get("body") if isinstance(frame, dict) else None
    if not isinstance(body, dict):
        return ""
    text = body.get("text")
    if not isinstance(text, dict):
        return ""
    return str(text.get("content") or "").strip()


def inbound_of(frame: dict[str, Any]) -> InboundMessage | None:
    """把企业微信的回调帧变成 `InboundMessage`。

    官方帧里消息 id 在 `body.msgid`、会话 id 在 `body.chatid`、发送者在
    `body.from.userid`（单聊没有 chatid 时，chatid 就是发送者的 userid）。这里
    对几种常见写法都留了退路，但**字段名是显式列出来的**，不做模糊猜测 ——
    取不到宁可留空，也不要拿错 id 去当幂等键。
    """
    text = text_of(frame)
    if not text:
        return None

    body = frame.get("body") if isinstance(frame, dict) else None
    body = body if isinstance(body, dict) else {}
    sender = body.get("from")
    sender = sender if isinstance(sender, dict) else {}

    sender_id = str(sender.get("userid") or body.get("from_userid") or "")
    chat_id = str(body.get("chatid") or body.get("chat_id") or sender_id)
    # 不拿 headers.req_id 顶消息 id：那是这次投递的请求号，不是可去重的消息 id。
    message_id = str(body.get("msgid") or body.get("message_id") or "")
    return InboundMessage(
        channel=CHANNEL_WECOM,
        text=text,
        chat_id=chat_id,
        sender_id=sender_id,
        sender_name=str(sender.get("name") or ""),
        message_id=message_id,
        is_group=str(body.get("chattype") or "").lower() == "group",
    )


class WecomProgressSink:
    """把进度用同一条 `reply_stream` 发出去（`finish=False`，最后一条才 `True`）。

    业务链在线程里跑，`reply_stream` 是协程 —— 用 `run_coroutine_threadsafe` 丢回
    事件循环，并**等它发完**（最多几秒）。等是故意的：不等的话，最终答案可能先于
    进度发出去。发失败只打日志，不影响答案。
    """

    def __init__(
        self,
        client: WSClient,
        frame: dict[str, Any],
        stream_id: str,
        loop: asyncio.AbstractEventLoop,
        *,
        timeout: float = 3.0,
    ) -> None:
        self._client = client
        self._frame = frame
        self._stream_id = stream_id
        self._loop = loop
        self._timeout = timeout

    def emit(self, event: ProgressEvent) -> None:
        future = asyncio.run_coroutine_threadsafe(
            self._client.reply_stream(
                self._frame, self._stream_id, event.text, False
            ),
            self._loop,
        )
        try:
            future.result(timeout=self._timeout)
        except Exception as error:  # noqa: BLE001 —— 进度是旁路，不许带走答案
            print(
                f"[进度] 企业微信这条没发出去（不影响答案）："
                f"{type(error).__name__}：{error}",
                file=sys.stderr,
            )


def build_bot(
    config: AppConfig,
    *,
    db_path: str | None = None,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | None = None,
    sync: bool = True,
    resync: int = DEFAULT_RESYNC_WINDOW,
    count: int = DEFAULT_COUNT,
    context: int = DEFAULT_CONTEXT,
) -> WSClient:
    """装好客户端并挂上处理器（**还没连**）。`client.run()` 才真的连。"""
    client = WSClient(
        WSClientOptions(
            bot_id=config.wecom.bot_id,
            secret=config.wecom.secret,
            ws_url=config.wecom.ws_url,
        )
    )

    def open_stack():
        # 每次回答新开一套：这条链在线程里跑，SQLite 连接不能跨线程共用
        return build_reply_stack(
            db_path,
            account=account,
            executable=executable,
            config_path=config_path,
        )

    def open_memory():
        # 搜记忆那条链（用户点名查某人的记录时走它），同样每次新开一套
        return build_memory_stack(db_path, config_path=config_path)

    def open_travel():
        # 行程那条链（路由判成 travel 的句子走它）。跟别的入口一样**每次新开一套**，
        # 跑完就关。**要地图**：用真高德（`amap=True`）—— 没配 key 会让这一格空着，
        # 壳那边会如实说"没配高德 key"，**不会偷偷用离线假地图顶上**。
        return build_travel_stack(db_path, config_path=config_path, amap=True)

    def open_agent():
        # 主 Agent（`[agent] enabled = true` 才装）：跟别的链一样**每次新开一套**。
        # 子 Agent 的工具表由壳现装（`interfaces/bot/main_agent.py`），开栈口就是上面那几个。
        return build_agent_stack(db_path, config_path=config_path)

    def open_chat():
        # 闲聊那条链（路由判成 unknown 的句子走它）。跟 open_stack 一样**每次新开一套** ——
        # 它在线程里跑，SQLite 连接不能跨线程共用。
        return build_chat_stack(db_path, config_path=config_path)

    def trip_note(chat_id: str) -> str:
        # 这个会话有没有进行中的行程（只读一行、读完就关）。路由据此把「三天」
        # 这类槽位句接回行程，主 Agent 也据此看出这是接着上次说。
        return travel_note(db_path or config.db_path, chat_id)

    def clear_pending(chat_id: str) -> None:
        # 取消这一趟时顺手清掉主 Agent 的「待答」（不然那句话会继续等答案）
        clear_agent_pending(db_path or config.db_path, chat_id)

    dispatcher = Dispatcher(
        open_stack,
        chat=open_chat,
        memory=open_memory,
        travel=open_travel,
        # **主 Agent 默认不装**：配了 `[agent] enabled = true` 才把"要干活"的句子
        # 交给它调度（回复链那条照样直连）
        agent=open_agent if config.agent_ready else None,
        router=build_command_router(config),
        travel_note=trip_note,
        agent_pending=clear_pending,
        sync=sync,
        resync=resync,
        count=count,
        context=context,
    )

    # ---- 重投去重 / 同人排队（2026-11-02）----
    # 企微没及时收到 ACK 会**重发同一条**（`msgid` 不变）：重发一次就多跑一遍链、
    # 多花一次钱、多发一遍话。只留最近 256 条，够覆盖重投窗口，也不会一直涨。
    seen: "deque[str]" = deque(maxlen=256)
    seen_set: set[str] = set()
    # 同一个人连发两条：两条同时丢进线程会互相覆盖（待答 / 行程 / 缓存都按会话存）。
    # 锁按 `chat_key` 分 —— 不同的人照样并行，同一人按顺序答。
    chat_locks: dict[str, asyncio.Lock] = {}

    def already_seen(inbound: InboundMessage) -> bool:
        if not inbound.message_id:
            return False
        key = f"{inbound.chat_id}|{inbound.message_id}"
        if key in seen_set:
            return True
        if len(seen) == seen.maxlen:
            seen_set.discard(seen[0])
        seen.append(key)
        seen_set.add(key)
        return False

    def lock_of(key: str) -> asyncio.Lock:
        return chat_locks.setdefault(key or CHANNEL_WECOM, asyncio.Lock())

    @client.on("message.text")
    async def on_text(frame: dict[str, Any]) -> None:
        inbound = inbound_of(frame)
        if inbound is None:
            return
        if inbound.is_group:
            # **群里不接话**（2026-11-02，Dispatcher 里还有一道）：连 ACK 都别发 ——
            # ACK 之后没有最终文，客户端会一直转圈。
            return
        if already_seen(inbound):
            return
        stream_id = generate_req_id("stream")
        await client.reply_stream(frame, stream_id, ACK, False)
        # 进度从线程里丢回这个循环发；ACK 之后继续用同一个 stream_id。
        sink = WecomProgressSink(client, frame, stream_id, asyncio.get_running_loop())
        try:
            async with lock_of(inbound.chat_key):
                outbound = await asyncio.to_thread(dispatcher.handle, inbound, sink=sink)
            reply = outbound.text
        except Exception as exc:  # 线程里炸了也不能让长连接跟着断
            reply = f"[!] 这次没跑成：{type(exc).__name__}：{exc}"
        await client.reply_stream(frame, stream_id, reply, True)

    @client.on("event.enter_chat")
    async def on_enter_chat(frame: dict[str, Any]) -> None:
        # 欢迎语必须 5 秒内回，这里只是一句死文本，不碰模型
        await client.reply_welcome(
            frame, {"msgtype": "text", "text": {"content": WELCOME}}
        )

    @client.on("error")
    def on_error(error: object) -> None:
        print(f"[!] 连接出错：{error}", file=sys.stderr)

    return client


__all__ = [
    "ACK",
    "WELCOME",
    "WecomProgressSink",
    "build_bot",
    "inbound_of",
    "text_of",
]
