# src/interfaces/bot/travel.py
"""行程那条链的入口壳 —— 路由判成 `travel` 时走这里。

只管五件事：

1. **没说是给谁排** → 问一句（不猜、不默认用"我"）；
2. **这台机器没配地图 / 没配模型 key** → 如实说，别装作排了；
3. 排成的 → 发**微信里能读的那一版**（`render_travel_plan_chat`：一行一个点，
   命令行那套 `════` 表格会糊成一片）；
4. 排不成的（材料里挑不出目的地、名字撞车、模型没成）→ 说清是哪一种；
5. 这一轮怎么记流水（`job_run.kind=travel`，详情里带路由理由）。

**不跨链兜底**：排不出来就说排不出来，不转去回复建议、也不转去闲聊 —— 那会把
"没排成"包装成"答了"。

**每一步都发进度**：一轮 30 秒起步，不给出口用户那边就是干等。细粒度的
`TOOL` / `MCP` / `VALIDATED` 由用例自己发（`TravelPlanUseCase(progress=…)`），
这里只补"开始/失败"这种外壳层面的话。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from src.application.dtos.chat_entry import (
    OUT_USAGE,
    InboundMessage,
    OutboundMessage,
)
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.run_record import TRAVEL_RUN_KIND, finish_run, start_run
from src.interfaces.stacks.travel import TravelStack
from src.interfaces.views.travel_plan import render_travel_plan_chat

TravelOpen = Callable[[], TravelStack]

# 三句"没排成"，**分开说**：没有名字 / 没装地图 / 这一下没成。
# 混成一句的话，用户不知道该去补名字还是补配置。
TRAVEL_NO_NAME_TEXT = (
    "给谁排？带上名字说一句，比如「规划 小林 寒假去杭州两天」。"
)
TRAVEL_NO_MAP_TEXT = (
    "行程要查地图，这台机器还没配高德 key（config.toml 的 `[amap] key`）。"
    "配好之后再说一遍，我就能排。"
)
# 失败时**只回这一句最终文**，不再额外发一条同文案的 FAILED 进度（2026-11-01）：
# 进度在 OpenClaw 那边走 `sendBlockReply`、最终文走 `sendFinalReply`，文案一样
# 用户就会收到两条一模一样的消息（企微因为复用同一个 stream 看不出来）。
TRAVEL_FAILED_TEXT = "这一下没排成（不是没去过，是这会儿没给成），再试一次？"
# 「算了 / 不去了」：把这一趟的槽位和上一版清掉，**不再花一次模型调用**
TRAVEL_CANCEL_TEXT = "好，这趟先放下。想重新弄的时候再说一遍就行。"


def handle_travel(
    inbound: InboundMessage,
    open_travel: TravelOpen,
    *,
    route=None,
    progress: ProgressReporter | None = None,
) -> OutboundMessage:
    """按名字排一次行程。**只在路由判成 travel 之后被调用。**

    **每一条路都留一条流水**（包括"没认出给谁排""没配 key"）—— 2026-10-23 真跑时：
    入口回了一句"给谁排"，`job_run` 里**一行都没有**，回头查不出发生了什么。
    """
    command = route.command if route is not None else None
    # 你这句话的后半截（"寒假去杭州两天、预算两千"）就是这次的要求 —— 材料那边
    # 会把它当**约束的唯一来源**带进 prompt（它不在任何聊天记录里）
    request = (command.focus if command is not None else "") or inbound.text

    chat_id = inbound.chat_key
    with open_travel() as stack:
        run_id = start_run(stack.run_log, TRAVEL_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] = {"asked": inbound.text, "request": request}
        if route is not None:
            detail["route"] = route.to_detail()
            if route.parse_trace:
                # **入口那一档原样说了什么**也要留下：这次就是它把 name 丢了
                detail["parse"] = route.parse_trace
        try:
            # 「算了 / 不去了」：这一趟先放下。**先于认人** —— 取消句里通常没有名字，
            # 走认人那一步只会回一句"给谁排？"
            if stack.memory is not None and stack.memory.is_cancel(inbound.text):
                stack.memory.forget(chat_id)
                detail["trip"] = {"cancelled": True}
                return OutboundMessage.reply(TRAVEL_CANCEL_TEXT, inbound)

            name = command.name if command is not None else ""
            if not name:
                name = _name_from_text(stack, inbound.text)
                if name:
                    detail["name_source"] = "入口没读出来，从整句话里认的"
            if not name and stack.memory is not None:
                # **接着说的时候没有名字是正常的**（「三天」「从南京出发」）——
                # 这一趟的联系人记在 `travel_session` 里，不用重新认人。
                live = stack.memory.recall(chat_id, now=datetime.now())
                if live is not None and live.contact:
                    name = live.contact
                    detail["name_source"] = "接着上一趟（联系人记在行程里）"
            detail["name"] = name
            if not name:
                error = "没认出给谁排"
                # 后台据此知道这是**有意的收手**，不是"跑着炸了"（见 runs.ts）
                detail["entry_blocked"] = error
                return OutboundMessage.reply(TRAVEL_NO_NAME_TEXT, inbound, OUT_USAGE)

            if progress is not None:
                progress.emit("parsed", f"给{name}排行程，先看他俩聊过什么")
            if not stack.config.llm_ready:
                error = "没配模型 key"
                detail["entry_blocked"] = error
                return OutboundMessage.reply(
                    "没配模型 key（config.toml 的 `[llm] api_key`），排不了。", inbound, OUT_USAGE
                )
            if stack.plan is None:
                error = "没配高德 key"
                detail["entry_blocked"] = error
                return OutboundMessage.reply(TRAVEL_NO_MAP_TEXT, inbound, OUT_USAGE)

            # 这一趟之前说过什么（槽位 + 最近几轮 + 上一版）。**模型看的是它，
            # 不是自己上一轮的记性** —— 子 Agent 无状态，连续性只能落在库里。
            trip = None
            block = ""
            trip_warnings: list[str] = []
            if stack.memory is not None:
                try:
                    trip = stack.memory.observe(
                        chat_id, contact=name, text=inbound.text, now=datetime.now()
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
                    if block and progress is not None:
                        progress.emit("parsed", "接着上次那趟改，不从头排")
            if trip_warnings:
                detail["trip_warnings"] = trip_warnings

            result = stack.plan.plan(
                name,
                # `request` 就是用户这一句（`[要求]` 读它）；这一趟已经说过的东西
                # 走 `context` —— 不能混进 request，否则预算校验会按上一版的钱审。
                request=request,
                context=block,
                budget_text=trip.session.slots.budget if trip is not None else "",
                # 已定的目的地 / 出发地 / 天数**要真的传进用例**：只放在 context 里，
                # 用例会再从材料里挑一个，warning 还会写"目的地是从材料里挑的" ——
                # 真跑第二轮就出现过（用户明明说了杭州）。
                destination=trip.session.slots.destination if trip is not None else "",
                origin=trip.session.slots.origin if trip is not None else "",
                days=trip.session.slots.days if trip is not None else 0,
                now=datetime.now(),
                # 细粒度那几步（开始排 / 地图查了 N 次 / 校验结果）由用例自己发
                progress=progress.as_sink() if progress is not None else None,
            )
            detail.update(result.to_detail())

            if result.blocked_reason:
                error = result.blocked_reason
                return OutboundMessage.reply(f"[!] {result.blocked_reason}", inbound, OUT_USAGE)
            if not result.plan.ok:
                # 模型没排出来（格式坏了 / 到上限被终止）—— 说清是这一下没成
                error = "；".join(result.warnings) or "模型没排出行程"
                return OutboundMessage.reply(TRAVEL_FAILED_TEXT, inbound, OUT_USAGE)
            text = render_travel_plan_chat(result)
            if stack.memory is not None:
                # 这一版记下来：下一句"把酒店换成民宿"就是在这上面改，不从头排。
                # **记不上不能吞掉这一版** —— 行程已经排好、要发给用户了。
                try:
                    saved = stack.memory.remember(
                        chat_id, contact=name, plan_text=text, now=datetime.now()
                    )
                except Exception as exc:  # noqa: BLE001
                    note = f"这一版没记下来（不影响这次行程）：{type(exc).__name__}：{exc}"
                    detail["trip_warnings"] = [*(detail.get("trip_warnings") or []), note]
                    saved = None
                if trip is not None and saved is not None:
                    # 流水里那份是**排之前**抄的（那时还没有上一版），这里补成排完的样子
                    detail["trip"] = {
                        **(detail.get("trip") or {}),
                        "turns": len(saved.turns),
                        "has_plan": True,
                    }
            return OutboundMessage.reply(text, inbound)
        except BaseException as exc:
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            finish_run(
                stack.run_log, run_id, TRAVEL_RUN_KIND,
                at=datetime.now(), error=error, detail=detail,
            )


def _name_from_text(stack: TravelStack, text: str) -> str:
    """**入口那一档没读出名字时，拿整句话去撞已知的人**。

    `ContactQueryUseCase.match` 里有一条"这句话包含这个名字"（分 0.5）——
    正好就是「帮我规划 小林 寒假去哪玩」这种：名字在句子中间。

    只采用**唯一命中**（撞车就问 —— 认错人比不回答严重得多）。名字太短的不认
    （一个字的备注名太容易误撞："妈"会撞上"爸妈家"）。
    """
    if stack.query is None:
        return ""
    try:
        matches = stack.query.match(text)
    except Exception:  # noqa: BLE001 —— 认人这一下坏了不该把整条链带走
        return ""
    if not matches:
        return ""
    top = matches[0]
    if len(matches) > 1 and matches[1].score == top.score:
        return ""
    display = top.session.display_name.strip()
    return display if len(display) >= 2 else ""


__all__ = [
    "TRAVEL_FAILED_TEXT",
    "TRAVEL_NO_MAP_TEXT",
    "TRAVEL_NO_NAME_TEXT",
    "TravelOpen",
    "handle_travel",
]
