# src/interfaces/cli/wechat_bridge.py
"""微信直连入口 —— OpenClaw 递进来一句话，回最终气泡文，路上还可能补几句进度。

`bot_cli` 是给人看的：认了谁、备了什么料、花没花钱，都摊在终端里。这里接的是
OpenClaw 的 `reply_dispatch` 钩子；中间过程不走 OpenClaw 自己的模型，所以走
`Dispatcher` —— 跟企业微信入口用的是同一条业务链。

进度写 stderr（`[进度] …`），插件把它当 block 回复发进微信；桥自己的告警和
traceback 也写 stderr，但插件只认 `[进度] ` 前缀，那些只进 OpenClaw 日志。
**stdout 只有最终文字** —— 钩子把它当最后一条回复发出去。

OpenClaw 插件（`integrations/openclaw-wechat`）走 **stdin 递 JSON**::

    echo '{"chat_id":"...","sender_id":"...","message_id":"...","text":"帮我回复 小红"}' \\
        | .venv/bin/python -m src.interfaces.cli.wechat_bridge

手动试也可以直接给一句话（argv 会按空格拼回去）::

    .venv/bin/python -m src.interfaces.cli.wechat_bridge "帮我回复 小红 关于 借钱"

空话退 1 并回一句人话：钩子那边会把 stdout 原样发出去，这里不返回空串，
免得微信里出现一条空消息。
"""

from __future__ import annotations

import json
import sys

from src.application.dtos.chat_entry import CHANNEL_OPENCLAW, InboundMessage
from src.infrastructure.config import load_config
from src.interfaces.bot.dispatcher import Dispatcher
from src.interfaces.bot.router_factory import build_command_router
from src.interfaces.stacks.agent import build_agent_stack, clear_agent_pending
from src.interfaces.stacks.chat import build_chat_stack
from src.interfaces.stacks.memory import build_memory_stack
from src.interfaces.stacks.reply import build_reply_stack
from src.interfaces.stacks.travel import build_travel_stack, travel_note
from src.interfaces.views.progress import StderrProgressSink


def open_stack():
    return build_reply_stack()


def open_memory():
    """搜记忆那条链（用户点名要查某个人的记录时走它）。每次新开一套。"""
    return build_memory_stack()


def open_travel():
    """行程那条链。跟 `open_stack` 一样**每句话新开一套**（SQLite 连接和客户端计数器
    都跟一轮走）。走真高德，没配 key 就让壳那边如实说。"""
    return build_travel_stack(amap=True)


def open_agent():
    '''主 Agent（`[agent] enabled = true` 才装）：每句话新开一套。'''
    return build_agent_stack()


def open_chat():
    """闲聊那条链（路由判成 `unknown` 的句子走它）。

    **每句话新开一套**，跟 `open_stack` 一样：SQLite 连接和模型客户端的计数器
    都不该跨调用攒着。没配 key 时它自己会退回那句老死文本（见 `bot/chat.py`）。
    """
    return build_chat_stack()


def parse_inbound(raw: str) -> InboundMessage | None:
    """把插件递来的 JSON（或手打的一句话）变成 `InboundMessage`。

    **channel 固定成 openclaw**：这个进程就是 OpenClaw 的壳，不让消息正文里
    一个 `channel` 字段改写来源。JSON 解析失败、或者根本不是对象时，整段当普通
    文字处理 —— 用户真发了一个以 `{` 开头的话，也不能被吞掉。
    """
    raw = raw.strip()
    if not raw:
        return None

    data: dict[str, object] = {}
    is_json_object = False
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            data = parsed
            is_json_object = True

    text = str(data.get("text") or "").strip() if is_json_object else raw
    if not text:
        return None

    return InboundMessage(
        channel=CHANNEL_OPENCLAW,
        text=text,
        chat_id=str(data.get("chat_id") or ""),
        sender_id=str(data.get("sender_id") or ""),
        sender_name=str(data.get("sender_name") or ""),
        message_id=str(data.get("message_id") or ""),
        is_group=bool(data.get("is_group", False)),
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    raw = " ".join(args).strip()
    if not raw:
        raw = sys.stdin.read().strip()

    inbound = parse_inbound(raw)
    if inbound is None:
        print("（没听到你说什么）")
        return 1

    dispatcher = Dispatcher(
        open_stack,
        chat=open_chat,
        memory=open_memory,
        travel=open_travel,
        agent=open_agent if load_config().agent_ready else None,
        router=build_command_router(load_config()),
        # 这个会话有没有进行中的行程（只读一行）—— 路由和主 Agent 都靠它
        travel_note=lambda chat_id: travel_note(load_config().db_path, chat_id),
        # 取消这一趟时顺手清掉主 Agent 的「待答」
        agent_pending=lambda chat_id: clear_agent_pending(
            load_config().db_path, chat_id
        ),
    )
    # 进度只走 stderr；stdout 必须只有最终文字（插件会把它原样发到微信）。
    print(dispatcher.handle(inbound, sink=StderrProgressSink()).text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
