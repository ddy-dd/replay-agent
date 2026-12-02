# src/interfaces/bot/main_agent.py
"""主 Agent 的入口壳 —— 路由判成"要干活"（旅游 / 查记录 / 说不清）时走这里。

跟另外三个壳（`answer.py` / `memory.py` / `travel.py`）的分工一样：壳只管
**认路、起栈、记账、把话说成人话**；"用哪个能力"交给主 Agent。

它做的事：

1. 把三条链的"开栈口"包成三个子 Agent 工具（`agent_tools.py`，**这一层才允许同时
   认识几条链**）；
2. 起一轮主 Agent（`AgentOrchestrator`），把进度接上；
3. 记一行 `job_run.kind=agent`，详情里有：这一轮派了谁、每个子 Agent 的结论、用了几个 token；
   子 Agent 自己那几行带着 `parent_run_id`，后台能对上父子；
4. 没答成（模型挂了 / 到轮数上限）就说清楚，**不拿别的链的产物顶上**。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime

from src.application.dtos.chat_entry import (
    OUT_USAGE,
    InboundMessage,
    OutboundMessage,
)
from src.application.ports.agent_session import AgentSession
from src.application.use_cases.agent_orchestrator import AgentOrchestrator
from src.application.use_cases.progress import ProgressReporter
from src.application.use_cases.run_record import AGENT_RUN_KIND, finish_run, start_run
from src.domain.services.cancel_words import is_cancel as _is_cancel_in_domain
from src.interfaces.bot.agent_tools import build_agent_tools
from src.interfaces.stacks.agent import AgentStack

AgentOpen = Callable[[], AgentStack]

# 主 Agent 没答成时的一句话（**跟"查不到"分开**：那是内容，这是这一下没成）
AGENT_FAILED_TEXT = "这一下没答上来（不是没这回事，是这会儿没成），再试一次？"

# ---- 人机确认（2026-10-24）----
# 待答状态活多久：跟子 Agent 缓存一个窗口，超了就作废（免得一句陈旧的问题把后面的话劫走）
SESSION_TTL_SECONDS = 30 * 60
# 一个任务最多问几轮，超过就不再问了（如实说"问了几轮还没定下来"）
MAX_ASKS = 3
# 用户想放下这件事时说的话：**词表只有 domain 那一份**（2026-11-01 统一，见上面的 import）。
# 以前这里另写一份（算了/取消/不用了/不弄了/先这样/放下吧），跟行程那条各认一半——
# 用户说「放下吧」主 Agent 放得下、行程却还在；说「不去了」反而被当成答案。
# 问题后面缀的那句（让人知道可以直接回一句、也可以放下）
QUESTION_TAIL = "（直接回我一句就行；这件事先放下就说「算了」）"


# 问完最多还能问几次时的那句
def _too_many_asks_text(asked: int) -> str:
    return (
        f"我问了 {asked} 轮还是没定下来 —— 先把这件事放着。"
        "等你想清楚了再跟我说一遍（比如「规划 小林 寒假去杭州两天」）。"
    )
# 一个子 Agent 都没装：这个入口只剩闲聊
AGENT_BARE_TEXT = "这个入口还没装能干活的手，只能陪你聊两句。"


def handle_agent(
    inbound: InboundMessage,
    open_agent: AgentOpen,
    *,
    reply: Callable | None = None,
    memory: Callable | None = None,
    travel: Callable | None = None,
    sync: bool = True,
    resync: int = 0,
    progress: ProgressReporter | None = None,
    trip_note: str = "",
) -> OutboundMessage:
    """跑一轮主 Agent。**只在路由判成"要干活"之后被调用。**

    `reply` / `memory` / `travel` 是三条链的开栈口（跟 Dispatcher 手里那几个是同一份）——
    没给的就不给主 Agent 那个工具，它也就不会去调。

    `trip_note` 是这个会话进行中的行程（一行字，没有就是空串）。**只给模型当线索**：
    它据此判断"三天"是接着上一趟说的，然后带着 `contact` 去调旅游子 Agent ——
    真正的槽位在 `travel_session` 里，不在这个 prompt 里。
    """
    with open_agent() as stack:
        if not stack.config.llm_ready:
            return OutboundMessage.reply(
                "没配模型 key（config.toml 的 `[llm] api_key`），这条链跑不了。",
                inbound, OUT_USAGE,
            )

        sessions = stack.sessions
        chat_key = inbound.chat_key
        pending = sessions.get(chat_key) if sessions is not None else None
        if pending is not None and _is_cancel(inbound.text):
            # **用户不想继续了**：清掉状态、回一句，不再跑模型（省一次调用）
            sessions.clear(chat_key)
            return OutboundMessage.reply("好，这件事先放下。想弄的时候再说一遍就行。", inbound)

        # 有在等回答的问题：**这句话当答案**，并且把原话一起带上重跑一轮
        # （`默认当答案`是你定的；将来要扩展成"让入口模型判一下"，改这里就行）
        asked = pending.question if pending is not None else ""
        answer = inbound.text if pending is not None else ""
        original = (pending.original or inbound.text) if pending is not None else inbound.text
        asks_used = pending.asks if pending is not None else 0
        scope = chat_key or "agent"
        # 行程槽位从**用户真说过的话**里抽。人机确认恢复那轮只给 `inbound.text`
        # （他答的那句「小林」）会把原始那句「帮我规划去杭州玩」丢掉 ——
        # 槽位里就没有杭州，下一句「三天」接不上。原话 + 答案一起给。
        trip_text = inbound.text if pending is None else f"{original}\n{inbound.text}"

        run_id = start_run(stack.run_log, AGENT_RUN_KIND, at=datetime.now())
        error = ""
        detail: dict[str, object] = {
            "input": inbound.text,
            "original": original,
            "channel": inbound.channel,
            "chat_id": inbound.chat_id,
            "sender_id": inbound.sender_id,
            "message_id": inbound.message_id,
        }
        if pending is not None:
            detail["answered"] = pending.to_detail()
            if progress is not None:
                progress.emit("parsed", f"接着上次的问题（{pending.question[:20]}）")
        if trip_note:
            # 有这个会话进行中的行程（只读一眼，真正的槽位在 travel_session 里）
            detail["trip_note"] = trip_note
        try:
            tools = build_agent_tools(
                open_travel=travel, open_memory=memory, open_reply=reply,
                progress=progress, parent_run_id=run_id,
                sync=sync, resync=resync,
                # **子 Agent 结论缓存**：入参没变就别重跑（你答完人机确认之后是新起一轮，
                # 上一轮派过的活靠它拿回来，不用再花十几秒 + 二十次地图调用）。
                # **有进行中的行程时不走缓存**：行程每说一句就变一版，而缓存按入参命中 ——
                # 同样一句「寒假去杭州两天」在改过之后会命中**旧的那一版**，还把
                # `travel_session` 的底稿跳过不更新。这里宁可贵一次。
                cache=stack.cache if not trip_note else None,
                scope=scope,
                # 用户原话：行程的槽位从这句里抽（主 Agent 转述过的不准）
                user_text=trip_text,
            )
            if not tools:
                # 有意的收手（这个入口一条链都没装），不是"跑着炸了"
                detail["entry_blocked"] = AGENT_BARE_TEXT
                return OutboundMessage.reply(AGENT_BARE_TEXT, inbound, OUT_USAGE)

            detail["tools"] = [tool.name for tool in tools]
            # **已完成清单**：这一趟之前同样入参拿到的结论（缓存里的）+ 新的这一轮
            # 会被拼进 prompt，模型就不会把同一件事再派一遍。
            # **有进行中的行程时把 travel_agent 那几条剔掉**：缓存已经关了，但清单里
            # 还摆着"上一版行程"的话，模型会以为这活已经干过，不再派 —— 用户说「三天」
            # 回来的还是两天那版。
            done = _done_lines(
                stack.cache, scope, skip=("travel_agent",) if trip_note else ()
            )
            orchestrator = AgentOrchestrator(advisor=stack.advisor, tools=tools)
            result = orchestrator.run(
                original,
                done=done,
                asked=asked,
                answer=answer,
                asks_left=MAX_ASKS - asks_used,
                trip=trip_note,
                progress=progress.as_sink() if progress is not None else None,
            )
            detail.update(result.to_detail())
            if progress is not None:
                detail["progress"] = progress.to_detail()

            if result.question:
                # **停下来问用户**：发出去 + 记下待答（只存"问什么 / 原话 / 问过几次"）
                if asks_used >= MAX_ASKS:
                    if sessions is not None:
                        sessions.clear(chat_key)
                    detail["ask_limit"] = True
                    return OutboundMessage.reply(_too_many_asks_text(asks_used), inbound)
                if sessions is not None and chat_key:
                    sessions.start(
                        AgentSession(
                            chat_id=chat_key,
                            question=result.question,
                            original=original,
                            options=result.options,
                            asks=asks_used + 1,
                        ),
                        ttl_seconds=SESSION_TTL_SECONDS,
                    )
                if progress is not None:
                    progress.emit("parsed", "缺东西，问他一句")
                return OutboundMessage.reply(_question_text(result.question, result.options), inbound)

            # 正常答完：**这一轮之前有没有在等回答**，有就清掉（任务结束了）
            # 用 `chat_key` 而不是 `inbound.chat_id`：待答是**按 chat_key 存**的
            # （上面 `sessions.get(chat_key)` / `sessions.start(chat_id=chat_key)`）。
            # 只给 sender_id、chat_id 为空的入口（OpenClaw 桥可以产生这种入站）里，
            # 清 `chat_id` 清的是空串 —— 那一行待答留着，之后 30 分钟里用户的每句话
            # 都会被当成上一问的答案（2026-11-01 修）。
            #
            # **没答成时别清**（2026-11-02）：这一轮把用户刚才那个答案吃掉了，
            # 清掉的话他得从头再说一遍；留着的话下一句还当答案重试一次，
            # 跟"再试一次？"那句话对得上。
            if pending is not None and sessions is not None and result.ok:
                sessions.clear(chat_key)
            if not result.ok:
                error = result.reason or "主助手没答上来"
                return OutboundMessage.reply(AGENT_FAILED_TEXT, inbound, OUT_USAGE)
            return OutboundMessage.reply(result.text, inbound)
        except BaseException as exc:
            error = f"{type(exc).__name__}：{exc}"
            raise
        finally:
            finish_run(
                stack.run_log, run_id, AGENT_RUN_KIND,
                at=datetime.now(), error=error, detail=detail,
            )


__all__ = ["AGENT_BARE_TEXT", "AGENT_FAILED_TEXT", "AgentOpen", "handle_agent"]


def _is_cancel(text: str) -> bool:
    """「这件事先放下」。判据跟行程那条**同一份**（整句、去掉尾部语气词）。"""
    return _is_cancel_in_domain(text)


def _question_text(question: str, options: Sequence[str]) -> str:
    """把问题发给用户：带编号的选项 + 一句"怎么答/怎么放下"。"""
    lines = [question.strip()]
    for index, option in enumerate(options, start=1):
        text = option.strip()
        if re.match(r"^\d+\s*[)）.、]", text):
            lines.append(f"  {text}")          # 模型自己编号了，别再套一层
        else:
            lines.append(f"  {index}) {text}")
    lines.append(QUESTION_TAIL)
    return "\n".join(lines)


def _done_lines(
    cache, scope: str, *, limit: int = 5, skip: Sequence[str] = ()
) -> list[str]:
    """**已完成清单**（给主 Agent 看的）：之前同样入参拿到的结论。

    只摆"工具 + 入参 + 结论摘要"三样，摘要截到 120 字 —— 清单是给人做判断用的，
    不是把整份行程抄进 prompt（那会把上下文撑爆，还容易被模型改数字）。

    `skip` 里的工具整条不摆：有进行中的行程时 `travel_agent` 的旧结论是**上一版**，
    摆出来等于告诉模型"这活干过了"，它会跳过重新排。
    """
    if cache is None:
        return []
    skipped = set(skip)
    lines: list[str] = []
    for entry in cache.recent(scope=scope, limit=limit + len(skipped)):
        if entry.tool in skipped or len(lines) >= limit:
            continue
        args = entry.key if len(entry.key) <= 80 else entry.key[:79] + "…"
        digest = " ".join((entry.digest or "").split())
        if len(digest) > 120:
            digest = digest[:119] + "…"
        lines.append(f"{entry.tool}（{args}）→ {digest}")
    return lines
