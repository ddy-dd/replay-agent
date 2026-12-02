# src/interfaces/bot/dispatcher.py
"""入口后面的唯一分流点：收到 `InboundMessage`，按 `CommandRouter` 交回 `OutboundMessage`。

**这个文件是唯一同时 import 两条以上链的地方**（现在 import 回复链 + 旅游链 + 搜记忆链
+ 闲聊链 + 主 Agent；行程链早就接上了）。企业微信和 OpenClaw 都只认这个接口，
不各自判断"这句话是回复还是旅游还是闲聊"—— 那样两边迟早各分一套，分错了还没人发现。

分叉是这几种：

    reply   -> handle_text（现有回复链）**直连，不绕主 Agent**（2 秒预算）
    agent   -> 装了主 Agent 时，下面三类都交给它调度（它自己挑子 Agent，可连调几个）：
    travel  -> handle_travel（行程链：认人 → 攒偏好 → 带地图排 → 校验 → 最多改一次）
    memory  -> 搜记忆链（handle_memory）：**用户点名要查某个人的记录**（RAG + 库），
               agent 自己决定查几次，再写成一段回答
    unknown -> 闲聊链（handle_chat）：**普通问答**，可以瞎聊，也能自己调工具
               （function call / MCP）。没装闲聊链的入口退回那句死文本。

**不做跨链兜底**：回复链失败不能掉进旅游链，反过来也一样；路由自己出错也只落
`unknown`，不会猜一个意图。每条链各自建 stack、各自一份 prompt 和 DTO。

进度在这里先发 `routed`，后面回复链的 `parsed` / `memory` / `tool` / `failed` 用同一个
`ProgressReporter` 继续发；发送口由入口传进来（企微流式、命令行 stderr、OpenClaw
插件把 `[进度] …` 转成微信 block 回复）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from src.application.dtos.chat_entry import (
    OUT_IGNORED,
    OUT_USAGE,
    InboundMessage,
    OutboundMessage,
)
from src.application.dtos.progress import ROUTED
from src.application.ports.progress import ProgressSink
from src.application.use_cases.command_router import (
    MEMORY,
    REPLY,
    SOURCE_RULES,
    TRAVEL,
    TRAVEL_PLACEHOLDER,
    CommandRouter,
    RouteDecision,
    unknown_text,
)
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.reply_suggestion import DEFAULT_CONTEXT, DEFAULT_COUNT
from src.domain.services.travel_slots import is_cancel
from src.interfaces.bot.answer import OpenStack, handle_text
from src.interfaces.bot.chat import ChatOpen, handle_chat
from src.interfaces.bot.main_agent import AgentOpen, handle_agent
from src.interfaces.bot.memory import MemoryOpen, handle_memory
from src.interfaces.bot.travel import TravelOpen, handle_travel


# 这个入口没装搜记忆链时回的话（三个入口都会装，通常见不到）
MEMORY_UNAVAILABLE = "这个入口还没装记忆检索。换个入口，或者等它接上。"


@dataclass(frozen=True)
class Dispatcher:
    """把入口的壳和三条业务链接起来。"""

    open_stack: OpenStack
    router: CommandRouter = field(default_factory=CommandRouter)
    # **闲聊那条链**（2026-10-22 加）：路由判成 unknown 的句子交给它答。
    # 不给就退回那句老死文本 —— 轻量入口（只想要回复链）不用装它。
    chat: ChatOpen | None = None
    # **搜记忆那条链**（2026-10-22 加）：用户点名要查某个人的记录时走它。
    # 同样不给就回一句"这个入口没装检索"。
    memory: MemoryOpen | None = None
    # **行程那条链**（2026-10-23 加）：路由判成 travel 的句子走它。
    # 不给就回一句"这个入口没装行程规划"（命令行那个回显工具就是这种）。
    travel: TravelOpen | None = None
    # **主 Agent**（2026-10-24）：装了就"要干活"的三类（旅游 / 查记录 / 说不清）
    # 全交给它调度 —— 它自己决定调哪个子 Agent、要不要连调两个。
    # **回复链那条保持直连**：显式回复前缀走的是 2 秒预算，不能多绕一圈模型。
    agent: AgentOpen | None = None
    # **进行中的行程**（2026-10-26）：给一个"会话 → 一行字"的读口，路由据此知道
    # 「三天」是在接着说行程，主 Agent 也能看出这是在补条件。没有行程就是空串。
    # 给的是**函数而不是连接**：入口每句话只读一眼、读完就关（见 `travel_note`）。
    travel_note: Callable[[str], str] | None = None
    # **清主 Agent 的「待答」**（2026-10-27）：取消这一趟时顺手清掉，否则那句
    # 没答的问题会在 30 分钟内继续劫持下一句话。入口给一个"写了就关"的函数。
    agent_pending: Callable[[str], None] | None = None
    sync: bool = True
    resync: int = DEFAULT_RESYNC_WINDOW
    count: int = DEFAULT_COUNT
    context: int = DEFAULT_CONTEXT

    def handle(
        self,
        inbound: InboundMessage,
        *,
        sink: ProgressSink | None = None,
        travel_active: bool = False,
    ) -> OutboundMessage:
        """`sink` 是这一轮的进度出口；不给就只记录、不发。

        `travel_active` 是"当前这个会话有没有进行中的行程"。装了 `travel_note` 就
        按它自己读（`travel_session` 里那一行），调用方不必再传；两处都给时以
        "有行程"为准 —— 这是安全的那一侧（槽位句进旅游链，最多多问一句）。
        """
        progress = ProgressReporter(sink)
        # **群聊不接话**（2026-11-02）：`is_group` 以前解析了没人消费，群里每句话
        # 都会走完整条链 —— 既刷屏，又把"回复建议 / 我的画像"这种给一对一用的东西
        # 答给一屋子人。壳那边最好连 ACK 都不发（企微流式 ACK 了不发最终文会转圈），
        # 这里再挡一道，别的入口（桥、命令行）也不会漏。
        if inbound.is_group:
            return OutboundMessage.reply("", inbound, OUT_IGNORED)
        # 会话 key 只在这里算一次（`chat_key` = chat_id 优先，退到 sender_id）——
        # 跟 `handle_travel` / `handle_agent` 写进去的那个必须是同一个。
        note = self.travel_note(inbound.chat_key) if self.travel_note is not None else ""
        # 「算了 / 不去了」在**有行程的时候**是行程链的事：清掉那一趟再回一句。
        # 这条判断放在岔路口（它是唯一可以同时认识几条链的地方）—— 路由那边
        # 只管"像不像一个槽位回答"，不该 import 旅游链的词表。
        cancel_trip = bool(note) and is_cancel(inbound.text)
        decision = (
            RouteDecision(TRAVEL, SOURCE_RULES, "活跃行程里的取消句")
            if cancel_trip
            else self.router.route(inbound.text, travel_active=travel_active or bool(note))
        )

        if decision.intent == REPLY:
            progress.emit(ROUTED, "这是回复请求，正在找最近的话")
            return handle_text(
                inbound,
                self.open_stack,
                sync=self.sync,
                resync=self.resync,
                count=self.count,
                context=self.context,
                progress=progress,
                route=decision,
            )

        if cancel_trip and self.travel is not None:
            # **在交给主 Agent 之前**：取消这一趟得由行程链自己清（它手里有 store），
            # 主 Agent 不认识 `travel_session`，绕它一圈只会多花一次模型调用。
            # 顺手把主 Agent 那条「待答」也清掉 —— 不然那句话会继续等一个答案。
            if self.agent_pending is not None:
                try:
                    self.agent_pending(inbound.chat_key)
                except Exception:  # noqa: BLE001 —— 清状态失败不该挡住取消
                    pass
            progress.emit(ROUTED, "这趟先放下")
            return handle_travel(
                inbound, self.travel, route=decision, progress=progress
            )

        if self.agent is not None and decision.intent != REPLY:
            # 旅游 / 查记录 / 说不清 —— 都交给主 Agent（它手里有子 Agent 工具，
            # 自己挑；`travel`/`memory` 那两条直连分支就成了"没装主 Agent"时的退路）
            progress.emit(ROUTED, "这句交给主助手，它来决定用哪个能力")
            return handle_agent(
                inbound, self.agent,
                reply=self.open_stack, memory=self.memory, travel=self.travel,
                sync=self.sync, resync=self.resync, progress=progress,
                trip_note=note,
            )

        if decision.intent == TRAVEL:
            if self.travel is not None:
                progress.emit(ROUTED, "这是行程规划，先看他俩聊过什么")
                return handle_travel(
                    inbound, self.travel, route=decision, progress=progress
                )
            progress.emit(ROUTED, "这是行程规划，可这个入口没装地图")
            return OutboundMessage.reply(TRAVEL_PLACEHOLDER, inbound, OUT_USAGE)

        if decision.intent == MEMORY:
            if self.memory is not None:
                progress.emit(ROUTED, "这是查记录，我先认人再翻")
                return handle_memory(
                    inbound, self.memory, route=decision, progress=progress
                )
            progress.emit(ROUTED, "这是查记录，可这个入口没装检索")
            return OutboundMessage.reply(MEMORY_UNAVAILABLE, inbound, OUT_USAGE)

        # unknown：**既不是替谁写话，也不是排行程 —— 那就是一个普通问题**，
        # 交给闲聊链答（它可以瞎聊，也能自己调工具）。用户 2026-10-22 定的。
        if self.chat is not None:
            progress.emit(ROUTED, "这句不是回复也不是行程，我当普通问题答")
            return handle_chat(inbound, self.chat, route=decision, progress=progress)

        # 没装闲聊链的入口：还是那句死文本，别装作答了
        progress.emit(ROUTED, "这句没听出是回复还是行程，我先问清楚")
        return OutboundMessage.reply(unknown_text(travel_active=travel_active), inbound, OUT_USAGE)


__all__ = ["MEMORY_UNAVAILABLE", "Dispatcher"]
