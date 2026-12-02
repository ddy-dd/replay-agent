# src/application/use_cases/command_router.py
"""入口那句话是回复、旅游，还是没听出来 —— **规则优先，LLM 只在规则漏了时可选兜底**。

规则表就写在下面，从上到下命中即停（`route`）：

    1. 显式回复前缀                  -> reply
    2. 命中文旅词                    -> travel
    3. 有活跃行程会话 + 明确槽位回答 -> travel
    4. 都不命中                      -> unknown

**规则命中的句子不调 LLM**：最常见的「帮我回复 …」不该为路由多等两秒。LLM 那一档
只有 `mode="hybrid"` 且规则没命中时才会被调用；它超时、429、返回不合法，一律落
`unknown`，**不退回 reply、也不转另一条链**。

**`unknown` 没有 prompt**：路由只产出 `intent`，prompt 归各自的链所有。给 unknown
接一条链的 prompt，就得先猜该塞联系人的画像还是行程槽位 —— 猜错就是把两条链串起来。
它只按状态回一句死文本（见 `unknown_text`）。

规则本身**不许把入口带崩**：`route` 里任何异常都收成 `unknown`，原因写进 `reason`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Protocol

from src.application.use_cases.reply_command import (
    PREFIXES,
    EntryReading,
    ReplyCommand,
    parse,
)

REPLY = "reply"
TRAVEL = "travel"
UNKNOWN = "unknown"
# 用户点名要查某个人的记录（RAG + 库）。**规则判不出来**（"查一下"这种说法太泛），
# 只由入口那一档模型给。
MEMORY = "memory"
INTENTS = (REPLY, TRAVEL, UNKNOWN, MEMORY)

SOURCE_RULES = "rules"
# 入口那一档模型读的（合并之后只剩这一档：判链和拆句是同一次调用）
SOURCE_LLM = "llm"

# 旅游词 —— **显式名单，命中即停**。加词、删词都只动这一处。
# 顺序只影响 `reason` 里报哪个词，不影响分类结果。
TRAVEL_WORDS: tuple[str, ...] = (
    "旅游", "旅行", "行程", "规划", "攻略", "去哪玩",
    "酒店", "景点", "路线", "玩几天", "度假",
)

# 活跃行程会话里的「明确槽位回答」。**只认整句长得像槽位**，不做关键词命中 ——
# 「周末来不来」里也有「周末」，但它不是行程槽位，不能因为上一轮在聊旅游就吞掉。
# 拿不准的落 `unknown` 反问，比猜错强。
SLOT_ANSWERS: tuple[re.Pattern[str], ...] = (
    # 天数：三天 / 就 3 天 / 玩两天左右
    re.compile(r"^(?:就|大概|玩|待)?\s*(?:\d+|[一二两三四五六七八九十]+)\s*天(?:吧|左右|就行)?$"),
    # 出发地：从南京出发 / 出发地：南京
    re.compile(r"^(?:从.{1,12}出发|出发地[:：].{1,12})$"),
    # 预算：预算两千 / 预算 3000 块
    re.compile(r"^预算\s*.{1,16}$"),
    # 人均 / 花费：人均 800 / 一共 3000 元
    re.compile(r"^(?:人均|一共|总共)\s*(?:\d+|[一二两三四五六七八九十百千]+)\s*(?:元|块|千|万)?$"),
    # 日期：寒假 / 明年一月 / 1 月 20 号
    re.compile(r"^(?:寒假|暑假|过年|五一|十一|周末|下个月|月底|月初|明年.{0,6}|今年.{0,6})$"),
    re.compile(r"^(?:\d+|[一二三四五六七八九十]+)\s*月\s*(?:\d+|[一二三四五六七八九十]+)\s*[日号]$"),
    # 目的地：去南京 / 去南京玩三天
    re.compile(r"^去.{1,12}(?:玩|旅游|旅行)?(?:\s*\d+\s*天)?$"),
    # 人数：两个人 / 4 人
    re.compile(r"^(?:\d+|[一二两三四五六七八九十]+)\s*(?:个人|人)$"),
)

UNKNOWN_TEXT = (
    "没听出你要做哪件事。两种问法：\n"
    "  帮我回复 小红 关于 借钱\n"
    "  帮我规划去南京 3 天"
)

UNKNOWN_TRAVEL_TEXT = (
    "你是在接着说行程吗？直接回槽位就行，比如：\n"
    "  从南京出发，3 天，预算两千"
)

# **这个入口没装行程链**时回的话（2026-10-23：企微和 OpenClaw 两个入口已经装上了，
# 只剩 `bot_cli` 这个命令行回显工具没装）。**这里只说实话**，不假装能规划，
# 也不顺手转去别的链 —— 但要说清"去哪儿能用"。
TRAVEL_PLACEHOLDER = (
    "这个入口没装行程规划。企微和 OpenClaw 那边直接说"
    "「规划 小林 寒假去杭州两天」就行；命令行上可以用 `travel_cli plan`。"
)


@dataclass(frozen=True)
class RouteDecision:
    """路由回的东西：分到哪、谁判的、为什么，**外加这一次读出来的命令**。

    `command` 是"替谁、关于什么"（`EntryReading` 里那一半）。规则拆得出来的句子，
    这里也带着（省得回复链再拆一遍）；`source="model"` 时它是入口那次读出来的。
    `parse_trace` 只给后台看：模型原样吐的 json、失败原因、为什么没用它。
    """

    intent: str
    source: str = SOURCE_RULES
    reason: str = ""
    command: ReplyCommand | None = None
    parse_trace: dict[str, object] | None = None

    def to_detail(self) -> dict[str, object]:
        return {"intent": self.intent, "source": self.source, "reason": self.reason}


class EntryReader(Protocol):
    """入口那一档模型（`LlmCommandParser` 实现它）：**一次读全**意图和称呼。

    实现见 `infrastructure/adapters/llm/command_parser.py`（`LlmCommandParser`）。

    读不出来（不认识 / 没把握 / 调用失败）就把 `intent` 留空，别猜 ——
    兜底由 `CommandRouter` 按"规则看到了什么"决定。
    """

    def read(self, text: str) -> EntryReading: ...


@dataclass
class CommandRouter:
    """规则优先的分流器。

    **规则读全了就不调模型**（显式回复前缀 + 拆得出名字 / 旅游词 / 活跃会话的槽位回答）；
    **读不全才用 `entry` 那一档模型读一次** —— 一次同时拿到"走哪条链"和"替谁、关于什么"。
    没配 `entry` 就是纯规则（`unknown` 兜底），照样能用。

    分叉之后不回头、不兜底到别的链：这里只回答"这句是哪条链的"。
    """

    entry: EntryReader | None = None

    def route(self, text: str, *, travel_active: bool = False) -> RouteDecision:
        try:
            # `strip()` 也在 try 里：传进来要不是字符串（上游塞了怪东西），
            # 也落 unknown，不把入口带崩
            raw = (text or "").strip()
            decision, complete = self._by_rules(raw, travel_active=travel_active)
        except Exception as error:  # noqa: BLE001 —— 规则故障不能把入口带崩
            return RouteDecision(
                UNKNOWN, SOURCE_RULES, f"规则出错：{type(error).__name__}：{error}"
            )

        if complete:
            return decision
        if self.entry is None:
            # 没配那一档：规则看到什么就是什么（多半是 unknown）
            return decision or RouteDecision(
                UNKNOWN, SOURCE_RULES, "没有回复前缀，也没有旅游词"
            )
        return self._read_by_entry(raw, rules=decision, travel_active=travel_active)

    # ---- 规则那一档 ----

    def _by_rules(
        self, raw: str, *, travel_active: bool
    ) -> tuple[RouteDecision | None, bool]:
        """规则读出来的结果，以及**读全了没有**。

        `complete=False` 表示"还得让入口那一档补一次"：现在只有一种情况 ——
        显式回复前缀在、名字没拆出来（「帮我回复」后面忘打名字了）。
        """
        if not raw:
            return RouteDecision(UNKNOWN, SOURCE_RULES, "空话"), True
        if has_reply_prefix(raw):
            command = parse(raw)
            trace = _rule_trace(command)
            if command.ok:
                return (
                    RouteDecision(
                        REPLY, SOURCE_RULES, "显式回复前缀", command=command,
                        parse_trace=trace,
                    ),
                    True,
                )
            # 前缀在、名字不在 —— 让入口那一档补一次，补不上就回使用说明
            return (
                RouteDecision(
                    REPLY, SOURCE_RULES, "显式回复前缀（名字没拆出来）", command=command,
                    parse_trace=trace,
                ),
                False,
            )
        word = travel_word(raw)
        if word:
            # **意图定了，但"给谁排"还没读**：旅游词只说明"要规划"，名字往往在句子里
            # （「规划 小林 寒假去杭州」）—— 规则拆不可靠，让入口那一档补一次。
            # 它补不上（没配 / 没读出来）就照旧往上抛，由壳那边问一句"给谁排"。
            return RouteDecision(
                TRAVEL, SOURCE_RULES, f"命中旅游词「{word}」", parse_trace=_rule_trace(None)
            ), False
        if travel_active and is_slot_answer(raw):
            return (
                RouteDecision(TRAVEL, SOURCE_RULES, "活跃行程会话里的槽位回答"),
                True,
            )
        return None, False

    # ---- 入口那一档（唯一一次模型调用）----

    def _read_by_entry(
        self, raw: str, *, rules: RouteDecision | None, travel_active: bool
    ) -> RouteDecision:
        try:
            reading = self.entry.read(raw) if self.entry else None
        except Exception as error:  # noqa: BLE001 —— 那一档挂了也只是一句没读出来
            reading = None
            failure = f"{type(error).__name__}：{error}"
        else:
            failure = ""

        trace = _trace_of(self.entry, reading, failure)
        if reading is None or reading.intent not in INTENTS:
            # 没读出来：**规则看到什么就按什么**（前缀在就是回复，否则 unknown）
            if rules is not None:
                return replace(rules, parse_trace=trace, source=SOURCE_LLM)
            return RouteDecision(
                UNKNOWN, SOURCE_LLM, failure or "规则没读到，入口那一档也没读出来",
                parse_trace=trace,
            )
        if (
            rules is not None
            and rules.intent == TRAVEL
            and reading.command.ok
        ):
            # **规则说是旅游，模型补了名字**：意图不跟着模型走（规则在这一档是有把握的），
            # 只要它读出来的"替谁、要什么"。它说别的链也不改判 —— 否则
            # "规划 小林 寒假去杭州"被读成闲聊就白等了 30 秒。
            return replace(
                rules,
                command=reading.command,
                parse_trace=trace,
                reason=f"{rules.reason}；名字是入口那一档读出来的",
            )
        if reading.intent == MEMORY and not reading.command.ok:
            # 说了"要查记录"却没说是谁 —— **别挑一个人去查**，落 unknown 让他说清楚
            return RouteDecision(
                UNKNOWN, SOURCE_LLM, "说是要查记录，但没说查谁", parse_trace=trace
            )
        return RouteDecision(
            reading.intent,
            SOURCE_LLM,
            f"规则没读全，入口那一档读成 {reading.intent}",
            command=reading.command,
            parse_trace=trace,
        )


def _rule_trace(command) -> dict[str, object]:
    """规则那条路的"拆句经过"。

    以前规则命中时 `parse_trace` 是 None，`answer.py` 只能写一个空 dict，后台那张
    「③ 拆句」就显示"这一轮没留下拆句经过（加链路之前跑的）"—— 而「帮我回复 X」
    恰恰是**最常见**的那条路（2026-11-02 修）。形状跟模型那条一致（`_trace_of`），
    页面不用分两套。
    """
    return {
        "source": "rules",
        "model": "",
        "data": None,
        "error": "",
        "note": "规则拆的（没调入口模型）",
        "name": command.name if command is not None else "",
        "focus": command.focus if command is not None else "",
        "ok": bool(command is not None and command.ok),
    }


def _trace_of(
    entry: EntryReader | None, reading: EntryReading | None, failure: str
) -> dict[str, object]:
    """后台"链路"那一页要看的那份：谁读的、模型原样吐了什么、为什么没用上它。"""
    command = reading.command if reading is not None else None
    return {
        "source": "model",
        "model": str(getattr(entry, "model", "") or ""),
        "data": reading.data if reading is not None else None,
        "error": (reading.error if reading is not None else "") or failure,
        "note": reading.note if reading is not None else "",
        # 名字 / 重点 / 拆出来没有 —— 跟死表那条路同一个形状，
        # 后台那张「③ 拆句」才摆得出"最后拆出：名字「…」，重点「…」"
        "name": command.name if command is not None else "",
        "focus": command.focus if command is not None else "",
        "ok": bool(command is not None and command.ok),
    }


def has_reply_prefix(text: str) -> bool:
    """是不是以显式回复前缀开头。**只认开头**，不管后面拆不拆得出名字 ——
    「帮我回复」后面没名字，也该进回复链回 USAGE，而不是被当成别的意图。"""
    raw = (text or "").strip()
    return any(raw.startswith(prefix) for prefix in PREFIXES)


def travel_word(text: str) -> str:
    """命中的第一个旅游词；没有就是空串（报给后台看是哪个词触发的）。"""
    raw = (text or "").strip()
    for word in TRAVEL_WORDS:
        if word in raw:
            return word
    return ""


def is_slot_answer(text: str) -> bool:
    """整句是不是一个明确的行程槽位回答。"""
    raw = (text or "").strip()
    return any(pattern.match(raw) for pattern in SLOT_ANSWERS)


def unknown_text(*, travel_active: bool = False) -> str:
    """`unknown` 的死文本。只换句子，不进任何链、不调任何模型。"""
    return UNKNOWN_TRAVEL_TEXT if travel_active else UNKNOWN_TEXT


__all__ = [
    "CommandRouter",
    "INTENTS",
    "MEMORY",
    "EntryReader",
    "REPLY",
    "RouteDecision",
    "SLOT_ANSWERS",
    "SOURCE_LLM",
    "SOURCE_RULES",
    "TRAVEL",
    "TRAVEL_PLACEHOLDER",
    "TRAVEL_WORDS",
    "UNKNOWN",
    "UNKNOWN_TEXT",
    "UNKNOWN_TRAVEL_TEXT",
    "has_reply_prefix",
    "is_slot_answer",
    "travel_word",
    "unknown_text",
]
