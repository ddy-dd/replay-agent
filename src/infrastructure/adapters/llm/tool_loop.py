# src/infrastructure/adapters/llm/tool_loop.py
"""让模型自己动手的那套循环 —— **原生 function calling**（2026-11-12 换回来）。

## 为什么又换回来：当年的理由被复核推翻了

2026-10-23 从原生工具改成"每轮一个 json"，理由是两次真跑：deepseek-flash 连着
5 轮、30 多次调用还在查；而且"收回工具逼它作答"那一轮，它把想调的调用写成了正文。

2026-11-12 用一次离线探针在同一份 prompt、同一批工具上复核
（两版 qwen，13 次把「工具轮已经用完了」摆到它面前）：

- 主 Agent：2 轮工具就自己停；
- 排行程：**不会自己判断"查够了"** —— 给 6 轮预算就用 5 轮，给 10 轮就 10 轮各查
  一次；但**每一次看到"用完了"那句，下一次都直接交答案**（13/13）；
- 没有出现重复查，也没有再把调用写成正文（原生通道下调用和正文本来就是两条路）。

所以停不停是**轮次预算**在管，不是通道在管。当年那 86 轮发生在连预算提示都没有的
时候。既然原生通道更直接（工具声明走 `tools=`，不用在 prompt 里教它写 json），
就换回来 —— 只留这一套，旧的 json 协议删掉（git 里有）。

## 一遍循环长什么样

    system: 这条链的规矩
    user:   任务 + 能用工具（走 tools=）+ 轮次预算 + 最终答案的形状
    → 模型回 tool_calls → 我们执行 → 每个调用回一条 role=tool（内容是摘要）
    → 追加一句 [轮次] → 再问
    → 模型不回 tool_calls，回了一段话 = 最终答案

- **到轮数上限就终止**：不再"收工具逼作答"（那一手正是当年把调用逼成正文的原因）。
- **同一个查法不许问第二遍**（工具名 + 参数 hash）：整轮全是重复就终止；只重复
  一部分，那几个不执行、回一句"刚查过了"，其余照跑。
- 一轮可以一次给好几个调用（最多 `MAX_CALLS_PER_TURN`）。
- **进上下文的只有摘要**（`tool.digest(payload)`，字段白名单），原始返回留在
  `ToolRun` 里给后台和流水看。
- **工具炸了不带走整条链**：错误原样交回模型，让它决定换个查法还是收手。

## "停下来问用户"是一个工具

`ask_user`：只有 `allow_ask=True` 的链才把它声明给模型（主 Agent）。模型调它，
循环就停在这一轮、把问题和选项交回去；别的链没有这个工具，也就不会问。

## 为什么参数解析在适配器、执行在循环

适配器只管"发出去、把响应读成 `ToolTurn`"（`ToolCall.arguments` 已经解析好、
读坏了带 `error`）；执行、去重、轮次、摘要、上下文都是这一层的事。换模型只动
适配器，换规矩只动这里。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from src.application.ports.llm_client import LlmClient, LlmError, ToolCall

# 三种状态（对外那份 `LoopResult.action` 还是这三个词，后台/各链的 DTO 不用改）：
# - tool 不进这里：**要工具**是"这一轮还没完"，不落状态；
# - `finish` / `error` / `ask` 才是"这一轮到此为止"的三种收尾。
ACTION_TOOL = "tool"
ACTION_FINISH = "finish"
ACTION_ERROR = "error"
ACTION_ASK = "ask"
ACTIONS: tuple[str, ...] = (ACTION_TOOL, ACTION_FINISH, ACTION_ERROR, ACTION_ASK)

# 停下来问用户的工具名（只有 `allow_ask=True` 的链才声明它）
ASK_TOOL = "ask_user"

# 一轮最多执行几个调用（多出来的这一轮不执行，并明确告诉模型）
MAX_CALLS_PER_TURN = 8
# 工具回的那段原文往工作记忆里存多少（只影响 trace，不影响给模型看的摘要）
RETURNED_LIMIT = 400
# 进上下文的字面上限。超了就把**最老的**工具结果内容换成一句"已省略"——
# 工作记忆里还有原文，删的只是"再喂一遍给模型"的那份。
MAX_CONTEXT_CHARS = 16000
# 工具没给 digest() 时，退回原文前多少字
RAW_FALLBACK_CHARS = 600
# 每次工具结果的摘要上限（再长也对排行程没用了）
DIGEST_LIMIT = 1200
# 整轮循环的**墙上时间**上限。`max_turns` 数的是轮次，挡不住"每一轮都很慢"。
MAX_LOOP_SECONDS = 600

_TOO_MANY = "多次查询仍无法完成，任务终止"
_DROPPED = "（更早的工具结果已从上下文里删掉，原文在流水里；按已经看到的结论往下做）"
_ANSWER_NUDGE = (
    "[最终答案不合要求]\n"
    "上一次那段读不出来。这次**只输出约定的那段内容本身**（要 json 就只输出 json），"
    "不要解释、不要 markdown 代码块。"
)

_ASK_SPEC = {
    "type": "function",
    "function": {
        "name": ASK_TOOL,
        "description": (
            "停下来问用户一件事。**只有真的缺信息、又推不出来时**才用"
            "（是谁、去哪、几天）；问之前先看用户原话，能推出来的别问。一次把缺的问全。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "要问用户什么"},
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用户可能真会说的具体选项（想不出来就不写）",
                },
            },
            "required": ["question"],
        },
    },
}


@dataclass(frozen=True)
class ToolRun:
    """一次工具执行的记录 —— **工作记忆的一条**（原始形状，链无关）。

    各链再翻成自己的 DTO（回复链的 `ToolTrace` 就是从这里来的）。
    """

    round: int
    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    returned: str = ""            # 工具原样回的那段 json（截到 RETURNED_LIMIT）
    elapsed_ms: int = 0
    error: str = ""
    note: str = ""                # 工具自己写的那句人话（"回来 3 条"这种）
    digest: str = ""              # 进上下文的那份摘要（后台也摆出来：模型当时看到的就是它）
    items: tuple[dict, ...] = ()  # 工具回的那几条（每条带自己的来源标记）
    counts: dict = field(default_factory=dict)
    refused: str = ""             # 非空 = 没执行（重复检测挡下 / 超出本轮上限）


@dataclass(frozen=True)
class AgentRound:
    """一轮的记录（回复链的「调用链」那一页按它摆）。"""

    round: int
    action: str = ""              # tool / finish / error / ask / ""（调用失败）
    calls: int = 0                # 这一轮要了几个调用（不含被挡回去的）
    refused: int = 0
    elapsed_ms: int = 0
    note: str = ""


@dataclass(frozen=True)
class LoopResult:
    """跑完那一轮的结果。

    `action` 是最后落到哪个状态：
      - `finish` —— `content` 是模型最后那段话（各链自己解析）；
      - `error`  —— `reason` / `message` 说清为什么停（**这是有意的结果，不是崩溃**）；
      - `ask`    —— `question` / `options` 是它要问用户的；
      - `""`     —— 电路上的失败（调用挂、没跑成），看 `error`。
    """

    action: str = ""
    content: str = ""
    reason: str = ""
    message: str = ""
    # `action=ask` 时：问什么、可选的几个答案（给微信里那种"1) 杭州 2) 舟山"用）
    question: str = ""
    options: tuple[str, ...] = ()
    tool_runs: tuple[ToolRun, ...] = ()
    rounds: tuple[AgentRound, ...] = ()
    tool_rounds: int = 0
    elapsed_ms: int = 0
    error: str = ""
    warnings: tuple[str, ...] = ()


def run_tool_loop(
    client: LlmClient,
    *,
    system: str,
    user: str,
    tools: Sequence[object] = (),
    max_turns: int = 4,
    temperature: float,
    purpose: str,
    answer_hint: str = "",
    allow_ask: bool = False,
    max_seconds: float = MAX_LOOP_SECONDS,
    on_tool: Callable[["ToolRun"], None] | None = None,
    answer_check: Callable[[str], str] | None = None,
) -> LoopResult:
    """跑完整个循环，交一个 `LoopResult`。

    `max_turns` 数的是**工具轮**（答的那一轮不算）。`answer_hint` 是给模型的形状说明
    （比如"最终答案就是那三条回复建议的 json"）—— 各链不同，所以由调用方给。

    `on_tool`：**每跑完一个工具就回调一次**（不是等整轮结束再回放）—— 入口拿它
    发"正在查记录"的进度。挡回去的（重复 / 超一轮上限）不回调：它没执行。

    `answer_check`：最终答案的校验（返回空串 = 合格，非空 = 不合格的原因）。
    **不合格会重问一次**（跟以前 `complete_json` 的重试一个口径）；两次都不合格
    就如实终止。给的是"这段答案必须是 json"的链（回复 / 行程）。
    """
    started = time.monotonic()
    by_name = {_tool_name(tool): tool for tool in tools}
    by_name.pop("", None)
    specs = [_tool_spec(tool) for tool in by_name.values()]
    if allow_ask:
        specs.append(_ASK_SPEC)
    messages: list[dict] = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": (
                f"[任务]\n{user.strip()}\n\n"
                f"{_usage_block(answer_hint, allow_ask, max_turns)}"
            ),
        },
    ]
    runs: list[ToolRun] = []
    rounds: list[AgentRound] = []
    warnings: list[str] = []
    seen: dict[str, int] = {}      # 重复检测：工具名+参数 -> 第几次
    tool_rounds = 0
    answer_retried = False

    while True:
        index = len(rounds) + 1
        # 墙上时间上限：轮次没到、但这一轮已经跑太久了，就停在这儿。
        if max_seconds > 0 and time.monotonic() - started > max_seconds:
            elapsed = int(time.monotonic() - started)
            rounds.append(AgentRound(
                round=index, action=ACTION_ERROR,
                note=f"整轮跑了 {elapsed} 秒（上限 {int(max_seconds)} 秒）",
            ))
            return _result(
                started, runs, rounds, tool_rounds, warnings,
                action=ACTION_ERROR,
                reason=f"跑了 {elapsed} 秒还没查完（上限 {int(max_seconds)} 秒）",
                message="查得太久，先说到这儿，别硬编",
            )

        asked = time.monotonic()
        try:
            turn = client.chat_with_tools(
                messages=messages,
                tools=specs,
                temperature=temperature,
                # 轮次用 `#` 挂在后面，**不用 `:`** —— `:` 的第二段是"替谁跑"的那个人。
                purpose=f"{purpose}#turn{index}",
            )
        except LlmError as error:
            # **电路上的失败**（调用不通 / 超时 / 截断）—— 不是"模型说做不下去"
            rounds.append(AgentRound(
                round=index, action="", note=f"调用失败：{error}",
                elapsed_ms=_ms(asked),
            ))
            return _result(started, runs, rounds, tool_rounds, warnings,
                           action="", error=f"调用失败：{error}")

        calls = turn.calls
        if not calls:
            text = (turn.text or "").strip()
            if not text:
                rounds.append(AgentRound(
                    round=index, action=ACTION_ERROR, elapsed_ms=_ms(asked),
                ))
                return _result(started, runs, rounds, tool_rounds, warnings,
                               action=ACTION_ERROR, reason="模型这一轮没回内容",
                               message="模型这一轮什么都没说，先说到这儿")
            # **最终答案也得能读**（回复 / 行程要 json）：不合格就重问一次。
            # 以前是 `complete_json` 自己重试，换原生通道之后这一手落在了循环这边。
            problem = answer_check(text) if answer_check is not None else ""
            if problem and not answer_retried:
                rounds.append(AgentRound(round=index, action="bad_format",
                                         note=problem, elapsed_ms=_ms(asked)))
                messages.append({"role": "assistant", "content": text})
                messages.append({"role": "user", "content": _ANSWER_NUDGE})
                answer_retried = True
                continue
            if problem:
                rounds.append(AgentRound(round=index, action=ACTION_ERROR,
                                         note=problem, elapsed_ms=_ms(asked)))
                return _result(started, runs, rounds, tool_rounds, warnings,
                               action=ACTION_ERROR,
                               reason=f"模型连着两次没给出合法的最终答案：{problem}",
                               message="模型这一轮没按约定给答案，先说到这儿")
            rounds.append(AgentRound(round=index, action=ACTION_FINISH,
                                     elapsed_ms=_ms(asked)))
            return _result(started, runs, rounds, tool_rounds, warnings,
                           action=ACTION_FINISH, content=text)

        # ---- "停下来问用户"：它是工具，不是第四种 json ----
        ask = next((call for call in calls if call.name == ASK_TOOL), None)
        if ask is not None:
            if not allow_ask:
                # 这条链的 prompt 里压根没声明这个工具 —— 它自己要问，就是没按约定来
                rounds.append(AgentRound(round=index, action="bad_format",
                                         note="这条链不问用户", elapsed_ms=_ms(asked)))
                return _result(started, runs, rounds, tool_rounds, warnings,
                               action=ACTION_ERROR, reason="模型想反问，可这条链不问用户",
                               message="模型这一轮想反问，可这里没有这个规矩")
            question = str(ask.arguments.get("question") or "").strip()
            if not question:
                rounds.append(AgentRound(round=index, action="bad_format",
                                         note="说要问，却没写 question",
                                         elapsed_ms=_ms(asked)))
                return _result(started, runs, rounds, tool_rounds, warnings,
                               action=ACTION_ERROR, reason="说要问，但没写问什么",
                               message="模型这一轮没把问题写清楚，先说到这儿")
            options = _options(ask.arguments.get("options"))
            rounds.append(AgentRound(round=index, action=ACTION_ASK, note=question,
                                     elapsed_ms=_ms(asked)))
            return _result(started, runs, rounds, tool_rounds, warnings,
                           action=ACTION_ASK, question=question, options=options)

        # ---- 到上限就是终止（不再"收工具逼它作答"）----
        if tool_rounds >= max_turns:
            rounds.append(AgentRound(round=index, action=ACTION_ERROR, calls=len(calls),
                                     note=f"用满 {max_turns} 轮还在查", elapsed_ms=_ms(asked)))
            return _result(started, runs, rounds, tool_rounds, warnings,
                           action=ACTION_ERROR, reason=_TOO_MANY,
                           message=f"查了 {max_turns} 轮还是没查够，先说到这儿，不敢硬编")

        # 把 assistant 那条原样交回去（下一轮模型要看见自己调了什么）。
        # **id 只生成一次**：assistant 的 tool_calls 和下面 role=tool 的 call_id
        # 必须一模一样。以前两边各生成一个（一个用 position、一个用 len(messages)），
        # 碰上不返回 id 的网关就对不上，下一轮直接被 400 拒掉。
        call_ids = {
            position: (call.call_id or f"call_{index}_{position}")
            for position, call in enumerate(calls)
        }
        messages.append({
            "role": "assistant",
            "content": turn.text or None,
            "tool_calls": [_assistant_call(call, call_ids[position])
                           for position, call in enumerate(calls)],
        })

        fresh: list[ToolCall] = []
        dupes: list[tuple[ToolCall, int]] = []
        for call in calls:
            key = _call_key(call.name, call.arguments)
            if key in seen:
                dupes.append((call, seen[key]))
                continue
            seen[key] = seen.get(key, 0) + 1
            fresh.append(call)
        if not fresh:
            # 挡回去的那些也要留痕（"它想查什么、为什么没查"是要看得见的事）
            for call, count in dupes:
                runs.append(ToolRun(round=tool_rounds + 1, name=call.name,
                                    arguments=dict(call.arguments),
                                    refused=f"这个查法刚才查过了（第 {count + 1} 次问），没再跑"))
            rounds.append(AgentRound(round=index, action=ACTION_ERROR, calls=0,
                                     refused=len(dupes), note="整轮都是重复的查法",
                                     elapsed_ms=_ms(asked)))
            return _result(started, runs, rounds, tool_rounds, warnings,
                           action=ACTION_ERROR,
                           reason=f"同一个查法重复问了 {len(dupes)} 次，结果不会变",
                           message="同一个信息反复查也没查到，先说到这儿")

        tool_rounds += 1
        # 这些调用里**哪些真跑**（前 MAX_CALLS_PER_TURN 个新的），哪些挡回去。
        # 挡回去的也必须回一条 `role=tool` —— 少一个 tool_call_id，下一轮网关会 400。
        runnable = {id(call) for call in fresh[:MAX_CALLS_PER_TURN]}
        dup_counts = {id(call): count for call, count in dupes}
        executed: list[ToolRun] = []
        for position, call in enumerate(calls):
            if id(call) in dup_counts:
                note = (
                    f"这个查法刚才查过了（第 {dup_counts[id(call)] + 1} 次问），没再跑"
                )
                run = ToolRun(round=tool_rounds, name=call.name,
                              arguments=dict(call.arguments), refused=note)
            elif id(call) not in runnable:
                note = f"这一轮最多 {MAX_CALLS_PER_TURN} 个调用，这个没跑"
                run = ToolRun(round=tool_rounds, name=call.name,
                              arguments=dict(call.arguments), refused=note)
            elif call.error:
                run = ToolRun(round=tool_rounds, name=call.name,
                              arguments=dict(call.arguments), error=call.error,
                              digest=f"错误：{call.error}")
            else:
                run = _run_tool(call.name, call.arguments, by_name, tool_rounds)
            runs.append(run)
            executed.append(run)
            if on_tool is not None and id(call) in runnable:
                # **跑完就回**（不是等整轮结束再回放）：入口要的是"正在查"的进度
                _notify(on_tool, run)
            messages.append({
                "role": "tool",
                "tool_call_id": call_ids[position],
                "content": _tool_content(run),
            })
        if len(fresh) > MAX_CALLS_PER_TURN:
            warnings.append(f"一轮要了 {len(fresh)} 个调用，只跑了前 {MAX_CALLS_PER_TURN} 个")

        rounds.append(AgentRound(round=index, action=ACTION_TOOL,
                                 calls=sum(1 for run in executed if not run.refused),
                                 refused=sum(1 for run in executed if run.refused),
                                 elapsed_ms=_ms(asked)))
        messages.append({"role": "user", "content": _budget_block(tool_rounds, max_turns)})
        _trim_messages(messages)


def read_answer(result: LoopResult) -> tuple[str, str, tuple[str, ...]]:
    """把 `LoopResult` 读成（答案文本, 错误, 提醒）—— 各链都按这三样接自己的 DTO。

    - `finish` → 答案是模型最后那段话，错误空着；
    - `error`  → **没给成**（模型自己没答 / 用到上限）：答案空着，理由进错误。
      想跟用户说句话就自己拿 `result.message`（那一格是模型写的人话），
      **别把它当答案** —— 那会让"没答成"看起来像"答了"（`ok` 就成真的了）；
    - `""`     → 电路上的失败（调用挂了）：同样只有错误。
    """
    if result.action == ACTION_FINISH:
        return result.content, "", result.warnings
    if result.action == ACTION_ERROR:
        return "", result.reason or result.message or "模型说这轮做不下去", result.warnings
    return "", result.error or "模型没给成", result.warnings


def json_answer_check(parse: Callable[[str], object]) -> Callable[[str], str]:
    """给 `answer_check` 用：把"解析器抛 `LlmError`"翻成"不合格的原因"。

    回复链和行程链都要"最终那段必须是 json"，解析器各自不同（一个认代码围栏、
    一个走适配器那份），这层只管把异常转成一句给循环看的说明。
    """
    def check(text: str) -> str:
        try:
            parse(text)
        except LlmError as error:
            return str(error)
        return ""

    return check


def text_of_answer(content: str) -> str:
    """答案是 `{"text": "…"}` 时把那句话取出来；不是就原样返回。

    闲聊和搜记忆都是这个形状（要的就是一段能发出去的话）。**读不出来不报错** ——
    模型偶尔直接把话端上来（没套 `text`），那也是能用的答案。
    """
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content.strip()
    if isinstance(data, dict):
        text = str(data.get("text") or "").strip()
        if text:
            return text
    return content.strip()


# ---------------------------------------------------------------- 拼那几段上下文


def _usage_block(answer_hint: str, allow_ask: bool, max_turns: int) -> str:
    """任务之后那一段：工具怎么用、轮次预算、最终答案长什么样。"""
    lines = [
        "[工具怎么用]",
        f"- 要查的东西在工具里就**直接调用**；一轮可以同时调几个（最多 {MAX_CALLS_PER_TURN} 个）。",
        "- 参数照工具声明的 schema 写；**同一个工具 + 一模一样的参数别问第二遍**"
        "（会被挡回去，白花轮数）。",
        "- 拿到要的东西就**停下**，直接给最终答案 —— **别为了保险再查一遍**。",
        "- 查不到、参数不够、做不下去 → **照实说**，不许硬编一个结果交上去。",
    ]
    if allow_ask:
        lines.append(
            f"- 只有真的缺（是谁、去哪、几天）才调 `{ASK_TOOL}`，一次把缺的问全；"
            "能从用户原话推出来的别问。"
        )
    lines.append("")
    lines.append(_budget_block(0, max_turns))
    lines.append("")
    lines.append(
        "[最终答案]\n"
        "最终答案**直接作为你这一轮的消息输出**：不要解释、不要 markdown 代码块。"
    )
    if answer_hint.strip():
        lines.append(f"[最终答案的形状]\n{answer_hint.strip()}")
    return "\n".join(lines)


def _budget_block(done: int, limit: int) -> str:
    """每轮告诉模型"预算还剩多少"。

    2026-10-23 真跑（qwen3.8-flash）：它把 6 轮全用来"补时间"，每轮只查两三个，
    还反复查同一段路 —— **它不知道有上限**，直到被终止。摆出来它就收敛了。
    2026-11-12 复核：给 10 轮它就各查一次用满，看到"用完了"才停 —— 这句是真正
    起作用的那个约束，别删。
    """
    if done >= limit:
        return (
            f"[轮次] **工具轮已经用完了（{done}/{limit}）**：这一轮必须直接给出最终答案，"
            "**再要工具就会终止**。手上查到的够写多少就写多少，缺的写进 `unknown` / 如实说。"
        )
    if done == 0:
        return (
            f"[轮次] 工具轮最多 {limit} 轮（已经用了 0/{limit}，还剩 {limit} 轮）。"
            "够用就赶紧给最终答案，**上面查过的不要再查**。"
        )
    left = limit - done
    return (
        f"[轮次] 工具轮已经用了 {done}/{limit}，还剩 {left} 轮。"
        "**上面已经查过的不要再查**；"
        f"{left} 轮之后就必须直接给出最终答案。"
    )


def _trim_messages(messages: list[dict]) -> None:
    """上下文太长时，把**最老的**工具结果换成一句"已省略"。

    system 和第一个人 user 永远留着；assistant 的 `tool_calls` 只删内容不删调用
    （删了调用对不上 id，下一轮会被网关拒掉）。
    """
    total = sum(len(str(message.get("content") or "")) for message in messages)
    if total <= MAX_CONTEXT_CHARS:
        return
    for message in messages[2:]:
        if total <= MAX_CONTEXT_CHARS:
            break
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "")
        if content == _DROPPED:
            continue
        total -= len(content) - len(_DROPPED)
        message["content"] = _DROPPED


# ---------------------------------------------------------------- 读文件/工具


def _tool_name(tool: object) -> str:
    spec = getattr(tool, "spec", {}) or {}
    return str((spec.get("function") or {}).get("name") or "")


def _tool_spec(tool: object) -> dict:
    """工具的声明（`{"type": "function", "function": {...}}`），原样给 `tools=`。"""
    spec = getattr(tool, "spec", {}) or {}
    return dict(spec)


def _assistant_call(call: ToolCall, call_id: str) -> dict:
    """下一轮要交回去的 assistant `tool_calls` 那一项（参数用模型原来那串字）。"""
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": call.raw_arguments
            or json.dumps(call.arguments, ensure_ascii=False),
        },
    }


def _notify(on_tool: Callable[[ToolRun], None], run: ToolRun) -> None:
    """回调进度。**旁路**：进度坏了不能带走这一轮。"""
    try:
        on_tool(run)
    except Exception:  # noqa: BLE001
        pass


def _tool_content(run: ToolRun) -> str:
    """回给模型的一条 `role=tool`：**只放摘要**（原文在工作记忆里）。"""
    if run.refused:
        return run.refused
    if run.digest:
        return run.digest
    return f"错误：{run.error}" if run.error else "（没有可用的内容）"


def _options(raw: object) -> tuple[str, ...]:
    """`ask` 的选项。**字符串只按分隔符切一次，绝不按字符迭代**（2026-11-02）。

    模型偶尔把 options 写成一句话（「杭州 / 南京 / 舟山」），以前直接
    `for item in data.get("options")` —— 字符串迭代出来的是一个个汉字，
    微信里就成了「1) 杭 2) 州 3) 南 …」。列表照旧。
    """
    if isinstance(raw, str):
        parts = re.split(r"[、,，/／;；|]", raw)
    elif isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw]
    else:
        return ()
    return tuple(part.strip() for part in parts if part.strip())[:4]


def _call_key(name: str, arguments: dict[str, object]) -> str:
    return f"{name}|{json.dumps(arguments, sort_keys=True, ensure_ascii=False)}"


# ---------------------------------------------------------------- 跑一个工具


def _run_tool(
    name: str, arguments: dict[str, object], by_name: dict[str, object], round_index: int
) -> ToolRun:
    started = time.monotonic()
    tool = by_name.get(name)
    if tool is None:
        error = f"没有叫「{name}」的工具"
        return ToolRun(round=round_index, name=name, arguments=dict(arguments),
                       error=error, elapsed_ms=_ms(started),
                       digest=f"错误：{error}")
    try:
        payload = tool.run(arguments)      # type: ignore[attr-defined]
        error = ""
    except Exception as exc:  # noqa: BLE001 —— 工具的问题不该让用户看到 traceback
        error = f"{type(exc).__name__}：{exc}"
        payload = json.dumps({"error": error}, ensure_ascii=False)
    items, counts, note = _split(payload)
    if not error:
        # **工具不抛异常、但自己说"没做成"**（`{"error": …}`）—— 也算这一次失败。
        error = str(_payload_error(payload) or "")
    return ToolRun(
        round=round_index,
        name=name,
        arguments=dict(arguments),
        returned=payload[:RETURNED_LIMIT],
        elapsed_ms=_ms(started),
        error=error,
        note=note,
        digest=_digest(tool, payload),
        items=items,
        counts=counts,
    )


def _digest(tool: object, payload: str) -> str:
    """**进上下文的那份摘要由工具自己压**（字段白名单）。

    工具没写 `digest` 就退回原文（截一段）—— 那样 token 会涨，但不至于什么都没有。
    """
    summarizer: Callable[[str], str] | None = getattr(tool, "digest", None)
    if callable(summarizer):
        try:
            return str(summarizer(payload))[:DIGEST_LIMIT]
        except Exception:  # noqa: BLE001 —— 摘要坏了就用原文，别带走这一轮
            pass
    return payload[:RAW_FALLBACK_CHARS]


def _payload_error(payload: str) -> str:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return ""
    return str(data.get("error") or "").strip() if isinstance(data, dict) else ""


def _split(payload: str) -> tuple[tuple[dict, ...], dict, str]:
    """从工具回的那份 json 里取 `items` / `counts` / `note`（取不到就空手，不当成错）。"""
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return (), {}, ""
    if not isinstance(data, dict):
        return (), {}, ""
    raw_items = data.get("items")
    items = tuple(item for item in raw_items if isinstance(item, dict)) if isinstance(raw_items, list) else ()
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    note = str(data.get("note") or data.get("error") or "").strip()
    return items, dict(counts), note


def _result(
    started: float,
    runs: Sequence[ToolRun],
    rounds: Sequence[AgentRound],
    tool_rounds: int,
    warnings: Sequence[str],
    **kwargs: object,
) -> LoopResult:
    return LoopResult(          # type: ignore[arg-type]
        tool_runs=tuple(runs),
        rounds=tuple(rounds),
        tool_rounds=tool_rounds,
        elapsed_ms=_ms(started),
        warnings=tuple(warnings),
        **kwargs,
    )


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


__all__ = [
    "ACTIONS",
    "ACTION_ASK",
    "ACTION_ERROR",
    "ACTION_FINISH",
    "ACTION_TOOL",
    "ASK_TOOL",
    "AgentRound",
    "LoopResult",
    "MAX_CALLS_PER_TURN",
    "MAX_CONTEXT_CHARS",
    "MAX_LOOP_SECONDS",
    "RETURNED_LIMIT",
    "ToolRun",
    "json_answer_check",
    "read_answer",
    "run_tool_loop",
    "text_of_answer",
]
