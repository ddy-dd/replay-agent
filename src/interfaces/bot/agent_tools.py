# src/interfaces/bot/agent_tools.py
"""三个子 Agent —— **在主 Agent 眼里就是三个工具**。

谁在这里出现是有讲究的：这一层（`interfaces/bot/`）**允许同时 import 几条链**
（跟 `dispatcher.py` 一个待遇），所以"把旅游 / 查记忆 / 写回复包成工具"这件事
只在这儿做；主 Agent 那层（`application/`）一个链都不认识。

三条链包法不一样，理由写在各自动手的地方：

- **旅游**：直接调用例 + 复用微信那版渲染。壳（`bot/travel.py`）那几句是**对人说的**
  （"给谁排？""这一下没排成"），当"给主 Agent 看的结论"太别扭；而且这样能顺手记下
  `parent_run_id`，后台看得出"这一趟是主 Agent 派下来的"。
- **查记忆**：同上，调用例。
- **写回复**：**直接调 `handle_text`**（那条壳）。它里面有认人、增量同步、备料、
  候选渲染、流水一整套，重写一遍等于养两份规矩；代价是它记的流水里暂时没有
  `parent_run_id`（以后从 `job_run` 反查也能对上）。

**每个工具都吃 `progress`**：子 Agent 自己的细粒度进度（"地图查了 N 次""校验结果"）
照常发得出去，不用主 Agent 转述。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from src.application.dtos.chat_entry import InboundMessage
from src.application.ports.agent_cache import AgentCache, AgentCacheEntry
from src.application.use_cases.command_router import REPLY, SOURCE_RULES, RouteDecision
from src.application.use_cases.message_sync import DEFAULT_RESYNC_WINDOW
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.reply_command import ReplyCommand
from src.application.use_cases.run_record import (
    MEMORY_RUN_KIND,
    TRAVEL_RUN_KIND,
    finish_run,
    start_run,
)
from src.interfaces.bot.answer import handle_text
from src.interfaces.bot.memory import MemoryOpen
from src.interfaces.bot.travel import TRAVEL_NO_MAP_TEXT, TravelOpen

# 子 Agent 在 prompt 里的名字（主 Agent 按这个名字挑）
TOOL_TRAVEL = "travel_agent"
TOOL_MEMORY = "memory_agent"
TOOL_REPLY = "reply_agent"

# 缓存活多久。**跟人机确认那个窗口一致**（30 分钟）：一轮"问一句 → 你答 → 接着干"
# 最多也就几分钟，过了这个窗口还拿旧结论就不合适了（聊天记录可能已经变了）。
CACHE_TTL_SECONDS = 30 * 60


@dataclass
class CachedAgentTool:
    """给子 Agent 套一层"**入参没变就别重跑**"（2026-10-24 你定的）。

    只存它交回来的那段 json（结论），**不存它的 messages、不存工具账本** ——
    所以子 Agent 仍然是无状态、不能暂停的；这一层只是调度前先查一下。

    失败不缓存（`{"error": …}` 不写），跟地图缓存一个口径。
    """

    inner: _Tool
    cache: AgentCache
    scope: str
    ttl_seconds: int = CACHE_TTL_SECONDS

    @property
    def spec(self) -> dict:
        return self.inner.spec

    @property
    def name(self) -> str:
        return str(self.inner.spec.get("function", {}).get("name") or "")

    def run(self, arguments: dict[str, object]) -> str:
        key = args_key(arguments)
        hit = self.cache.get(scope=self.scope, tool=self.name, key=key)
        if hit is not None:
            # **入参一模一样**：把上次的结论原样给回去，标一句"沿用的"
            return _mark_cached(hit.payload, hit.age_minutes)
        payload = self.inner.run(arguments)
        if not _payload(payload).get("error"):
            self.cache.put(
                AgentCacheEntry(
                    tool=self.name, key=key, payload=payload,
                    digest=self.inner.digest(payload)[:400], scope=self.scope,
                ),
                ttl_seconds=self.ttl_seconds,
            )
        return payload

    def digest(self, payload: str) -> str:
        text = self.inner.digest(payload)
        return f"（沿用刚才的结果）{text}" if _payload(payload).get("cached") else text


class _Tool:
    """三个工具共用的那层：参数取值、错误兜底、json 输出。

    **不抛异常**：错了回 `{"error": "…"}`，让主 Agent 自己决定换个法还是如实说
    （跟 `tool_loop` 对工具的要求一致）。
    """

    name = ""
    spec: dict = {}

    def __init__(
        self,
        *,
        progress: ProgressReporter | None = None,
        parent_run_id: int | None = None,
    ) -> None:
        self._progress = progress
        self._parent_run_id = parent_run_id

    def run(self, arguments: dict[str, object]) -> str:
        try:
            return json.dumps(self._call(arguments), ensure_ascii=False)
        except _ToolError as error:
            return json.dumps({"error": str(error)}, ensure_ascii=False)

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        raise NotImplementedError

    def digest(self, payload: str) -> str:
        data = _payload(payload)
        if data.get("error"):
            return f"没做成：{data['error']}"
        return str(data.get("text") or "").strip() or "（这个助手没给出内容）"

    def _detail_extra(self) -> dict[str, object]:
        return {"parent_run_id": self._parent_run_id} if self._parent_run_id else {}


class TravelAgentTool(_Tool):
    name = TOOL_TRAVEL
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_TRAVEL,
            "description": (
                "给某个人排一次出行的行程（几天怎么走、住哪片、怎么过去、哪天下雨）。"
                "`contact` 是用户原话里的称呼；`request` 是用户对这次出行的要求（原话那半截，"
                "比如「寒假去杭州两天预算两千」）；`destination` 是目的地 —— "
                "**with_history=false 时必须给**（不看历史就没有候选可挑）；"
                "`with_history` 表示要不要先翻他们过去的聊天当依据（用户说"
                "「别翻旧账 / 就按我说的来」就传 false）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "联系人称呼（逐字来自用户原话）"},
                    "request": {"type": "string", "description": "用户对这次出行的要求"},
                    "destination": {"type": "string", "description": "目的地（城市/地方）"},
                    "with_history": {
                        "type": "boolean",
                        "description": "要不要翻他们过去的聊天（默认 true）",
                    },
                },
                "required": ["contact"],
            },
        },
    }

    def __init__(
        self,
        open_travel: TravelOpen,
        *,
        progress: ProgressReporter | None = None,
        parent_run_id: int | None = None,
        chat_id: str = "",
        user_text: str = "",
    ) -> None:
        super().__init__(progress=progress, parent_run_id=parent_run_id)
        self._open = open_travel
        # 这一趟行程的记忆按**会话**存（跟 `handle_travel` 直连那条路共用一份），
        # 所以这里必须带上是哪个会话。
        self._chat_id = chat_id
        # **用户原话**（主 Agent 转述过的 `request` 不算）：槽位要从他真说的那句里抽，
        # 「三天」「预算两千」被改写过就抽不准了。
        self._user_text = user_text

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        from src.interfaces.views.travel_plan import render_travel_plan_chat

        contact = _text(arguments, "contact")
        request = _optional(arguments, "request")
        with self._open() as stack:
            if stack.plan is None:
                raise _ToolError(TRAVEL_NO_MAP_TEXT)
            run_id = start_run(stack.run_log, TRAVEL_RUN_KIND, at=datetime.now())
            error = ""
            detail: dict[str, object] = {"asked_by": TOOL_TRAVEL, **self._detail_extra()}
            try:
                # 这趟之前说过什么 —— 跟 `handle_travel` 直连那条路读的是**同一份**
                # （`travel_session`，按会话存）。槽位从用户原话里抽，不从主 Agent
                # 转述的 `request` 里抽。
                trip = None
                block = ""
                trip_warnings: list[str] = []
                if stack.memory is not None and self._chat_id:
                    try:
                        trip = stack.memory.observe(
                            self._chat_id,
                            contact=contact,
                            text=self._user_text or request or contact,
                            now=datetime.now(),
                        )
                    except Exception as exc:  # noqa: BLE001 —— 记忆坏了不该吞掉排好的行程
                        trip_warnings.append(
                            f"这一趟没记上（不影响排行程）：{type(exc).__name__}：{exc}"
                        )
                    if trip is not None:
                        block = stack.memory.block(trip.session)
                        detail["trip"] = {
                            "slots": trip.session.slots.summary(),
                            "turns": len(trip.session.turns),
                            "restarted": trip.restarted,
                            "has_plan": bool(trip.session.plan_text),
                        }
                        if trip.warnings:
                            trip_warnings.extend(trip.warnings)
                if trip_warnings:
                    detail["trip_warnings"] = trip_warnings

                result = stack.plan.plan(
                    contact,
                    # `request` 是这次要改的；这一趟已经说过的走 `context` ——
                    # 混在一起会让预算校验读到上一版里的旧数。
                    request=request,
                    context=block,
                    budget_text=trip.session.slots.budget if trip is not None else "",
                    # 主 Agent 没给目的地时用这一趟已定的那个；出发地/天数同理
                    destination=_optional(arguments, "destination")
                    or (trip.session.slots.destination if trip is not None else ""),
                    origin=trip.session.slots.origin if trip is not None else "",
                    days=trip.session.slots.days if trip is not None else 0,
                    with_history=bool(arguments.get("with_history", True)),
                    now=datetime.now(),
                    progress=self._progress.as_sink() if self._progress is not None else None,
                )
                detail.update(result.to_detail())
                text = render_travel_plan_chat(result)
                if stack.memory is not None and self._chat_id and result.plan.ok:
                    # 只有真排出来了才记 —— 失败那版不能当下一轮的底稿。
                    # **记不上也不能把这一版吞掉**：它已经排好了，要交回主 Agent。
                    try:
                        saved = stack.memory.remember(
                            self._chat_id, contact=contact, plan_text=text, now=datetime.now()
                        )
                    except Exception as exc:  # noqa: BLE001
                        note = f"这一版没记下来（不影响这次行程）：{type(exc).__name__}：{exc}"
                        detail["trip_warnings"] = [
                            *(detail.get("trip_warnings") or []), note
                        ]
                        saved = None
                    if trip is not None and saved is not None:
                        # 流水里那份是**排之前**抄的，这里补成排完的样子
                        detail["trip"] = {
                            **(detail.get("trip") or {}),
                            "turns": len(saved.turns),
                            "has_plan": True,
                        }
                ledger = result.ledger
                payload: dict[str, object] = {
                    "items": [],
                    "counts": {"map": sum(ledger.calls.values()) if ledger else 0},
                    "note": (
                        f"地图 {sum(ledger.calls.values())} 次"
                        f"、{len(ledger.failures)} 次没查成"
                        + (f"、{len(ledger.quota_refusals)} 次额度用完挡回去了"
                           if ledger.quota_refusals else "")
                        if ledger else ""
                    ),
                    "text": text,
                }
                if result.blocked_reason:
                    payload["error"] = result.blocked_reason
                    error = result.blocked_reason
                elif not result.plan.ok:
                    payload["error"] = "这一版没排出行程（模型没成或到轮数上限）"
                    error = "；".join(result.warnings) or "模型没排出行程"
                return payload
            finally:
                finish_run(
                    stack.run_log, run_id, TRAVEL_RUN_KIND,
                    at=datetime.now(), error=error, detail=detail,
                )


class MemoryAgentTool(_Tool):
    name = TOOL_MEMORY
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_MEMORY,
            "description": (
                "翻**某个人过去的聊天记录**，回答一个具体问题（TA 说过什么、喜欢什么、"
                "上次提的那个检查是什么时候、答应过什么）。`contact` 是用户原话里的称呼，"
                "`question` 是要问的事。**只查记录里有的**：查不到它就会说查不到。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "联系人称呼（逐字来自用户原话）"},
                    "question": {"type": "string", "description": "要查的事"},
                },
                "required": ["contact", "question"],
            },
        },
    }

    def __init__(
        self,
        open_memory: MemoryOpen,
        *,
        progress: ProgressReporter | None = None,
        parent_run_id: int | None = None,
    ) -> None:
        super().__init__(progress=progress, parent_run_id=parent_run_id)
        self._open = open_memory

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        contact = _text(arguments, "contact")
        question = _text(arguments, "question")
        with self._open() as stack:
            run_id = start_run(stack.run_log, MEMORY_RUN_KIND, at=datetime.now())
            error = ""
            detail: dict[str, object] = {
                "asked_by": TOOL_MEMORY, "question": question, **self._detail_extra(),
            }
            try:
                answer = stack.memory.ask(contact, question=question)
                detail.update(answer.to_detail())
                payload: dict[str, object] = {
                    "items": [],
                    "counts": {"memory": len(detail.get("tool_calls") or [])},
                    "text": answer.answer or "",
                }
                if answer.needs_clarification:
                    names = "、".join(answer.candidates)
                    payload["error"] = f"名字对上了不止一个会话：{names}"
                    error = "名字撞车"
                elif answer.blocked_reason:
                    payload["error"] = answer.blocked_reason
                    error = answer.blocked_reason
                elif not answer.ok:
                    payload["error"] = "没查成（模型这一下没给出来）"
                    error = "模型没给出来"
                return payload
            finally:
                finish_run(
                    stack.run_log, run_id, MEMORY_RUN_KIND,
                    at=datetime.now(), error=error, detail=detail,
                )


class ReplyAgentTool(_Tool):
    name = TOOL_REPLY
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_REPLY,
            "description": (
                "帮用户想**怎么回**某个人的一句话。`contact` 是用户原话里的称呼，"
                "`focus` 是那句话的重点（用户说「关于借钱」就传「借钱」）。"
                "回来的是一段可以直接发给用户的建议（候选话术 + 理由）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "contact": {"type": "string", "description": "联系人称呼（逐字来自用户原话）"},
                    "focus": {"type": "string", "description": "那句话的重点，没有就留空"},
                },
                "required": ["contact"],
            },
        },
    }

    def __init__(
        self,
        open_reply: Callable,
        *,
        sync: bool = True,
        resync: int = DEFAULT_RESYNC_WINDOW,
        progress: ProgressReporter | None = None,
        parent_run_id: int | None = None,
    ) -> None:
        super().__init__(progress=progress, parent_run_id=parent_run_id)
        self._open = open_reply
        self._sync = sync
        self._resync = resync

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        contact = _text(arguments, "contact")
        focus = _optional(arguments, "focus")
        # **人在主 Agent 那边**：这里只造一条最小的入站消息，`route` 直接给出"替谁、重点"，
        # 回复链就不用再拆一遍（跟 Dispatcher 传 route 一个路子）。
        inbound = InboundMessage(
            channel="agent", text=f"{contact} {focus}".strip(),
            chat_id="", sender_id="", message_id="",
        )
        route = RouteDecision(
            REPLY, SOURCE_RULES, f"{TOOL_REPLY} 派下来的",
            command=ReplyCommand(raw=inbound.text, name=contact, focus=focus),
        )
        out = handle_text(
            inbound, self._open,
            sync=self._sync, resync=self._resync,
            progress=self._progress, route=route,
        )
        return {"items": [], "counts": {}, "text": out.text}


# ---------------------------------------------------------------- 小工具


class _ToolError(RuntimeError):
    """工具自己"没做成"（参数不对、这条路走不通）—— 转成 `{"error": …}` 交回主 Agent。"""


def _payload(text: str) -> dict[str, object]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(arguments: dict[str, object], key: str) -> str:
    value = str(arguments.get(key) or "").strip()
    if not value:
        raise _ToolError(f"参数「{key}」是空的")
    return value


def _optional(arguments: dict[str, object], key: str) -> str:
    return str(arguments.get(key) or "").strip()


def build_agent_tools(
    *,
    open_travel: TravelOpen | None,
    open_memory: MemoryOpen | None,
    open_reply: Callable | None,
    progress: ProgressReporter | None = None,
    parent_run_id: int | None = None,
    sync: bool = True,
    resync: int = DEFAULT_RESYNC_WINDOW,
    cache: AgentCache | None = None,
    scope: str = "",
    ttl_seconds: int = CACHE_TTL_SECONDS,
    user_text: str = "",
) -> list:
    """装这套子 Agent：**哪条链没装就不给那个工具**（主 Agent 也就不会去调它）。

    `cache` 给了就把旅游 / 查记忆套上缓存（见 `CachedAgentTool`）。
    **回复子 Agent 不套**：它的结果取决于"对方刚发的那句话"，而入参里只有
    contact/focus —— 同一对入参换个上下文就会命中一份过期建议，那比慢更糟。
    """
    tools: list = []
    if open_travel is not None:
        tool: object = TravelAgentTool(
            open_travel, progress=progress, parent_run_id=parent_run_id,
            # 行程记忆按会话存：`scope` 就是 chat_id（主 Agent 那边也是这么传的）
            chat_id=scope, user_text=user_text,
        )
        if cache is not None:
            tool = CachedAgentTool(tool, cache, scope, ttl_seconds=ttl_seconds)  # type: ignore[arg-type]
        tools.append(tool)
    if open_memory is not None:
        tool = MemoryAgentTool(
            open_memory, progress=progress, parent_run_id=parent_run_id,
        )
        if cache is not None:
            tool = CachedAgentTool(tool, cache, scope, ttl_seconds=ttl_seconds)  # type: ignore[arg-type]
        tools.append(tool)
    if open_reply is not None:
        tools.append(ReplyAgentTool(
            open_reply, sync=sync, resync=resync,
            progress=progress, parent_run_id=parent_run_id,
        ))
    return tools


def args_key(arguments: dict[str, object]) -> str:
    """入参的规范化键（**就用这段 json 本身，不哈希**）。

    不哈希的理由：它同时是给主 Agent 看的"已完成清单"里那一行 —— 一眼能核对
    "这个任务是不是同一件事"，哈希就只剩一串看不懂的字母了。字符串去掉首尾空白，
    其它原样；键排序，保证同样的入参永远同一串。
    """
    normalized = {
        str(key): value.strip() if isinstance(value, str) else value
        for key, value in arguments.items()
    }
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True)


def _mark_cached(payload: str, age_minutes: int) -> str:
    """把缓存里那份结论标成"沿用的"，让主 Agent 知道这不是刚查的。"""
    data = _payload(payload)
    if not data:
        return payload
    data["cached"] = True
    data["note"] = f"沿用 {age_minutes} 分钟前同样的入参得到的结果（没有再跑一遍）"
    return json.dumps(data, ensure_ascii=False)


__all__ = [
    "CACHE_TTL_SECONDS",
    "CachedAgentTool",
    "MemoryAgentTool",
    "ReplyAgentTool",
    "TOOL_MEMORY",
    "TOOL_REPLY",
    "TOOL_TRAVEL",
    "TravelAgentTool",
    "args_key",
    "build_agent_tools",
]
