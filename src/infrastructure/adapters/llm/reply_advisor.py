# src/infrastructure/adapters/llm/reply_advisor.py
"""用大模型写候选回复 —— ReplyAdvisor 端口的实现。

只做三件事：拼 prompt、调模型、把返回的 json 翻译成 `Suggestion`。
翻译一律往保守方向兜底：

- 没有 text 的条目丢掉（why 可以空，text 空了这条就没意义）；
- 同一个 text 只留第一条（模型很爱换个说法重复给同一句）；
- 超过要的条数就截断（模型一口气给十条的话，后面几条通常是凑的）。

`refusal`（"这个说法不能这么发"）原样带回去，不做判断 —— 那是模型的分寸，不是这里的。
它和"一条都没写出来"是两回事：前者是对**某个说法**的否决，通常同时还会给不伤人的替代。

温度比抽事实高：抽事实要的是**可复现**（同一段对话两次抽一样的事实），
写回复要的是**不一样**（三条候选完全同义等于只给了一条）。

**2026-11-12 换回原生工具**：循环（含"没有工具时"）统一走 `tool_loop.py`，
`search_memory` 走 `tools=`，最终答案是模型最后那条消息（候选 json）。
2026-10-23 那版的 json 三态协议已经删掉（理由见 `tool_loop.py` 开头）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from src.application.dtos.reply_result import (
    ModelTrace,
    ReplyBrief,
    ReplyDraft,
    ToolTrace,
)
from src.application.ports.llm_client import LlmClient, LlmError
from src.application.ports.reply_advisor import ReplyTool
from src.domain.entities.reply_suggestion import Suggestion
from src.infrastructure.adapters.llm.prompt_templates import (
    build_reply_system,
    build_reply_user,
)
from src.infrastructure.adapters.llm.tool_loop import (
    ACTION_FINISH,
    ToolRun,
    json_answer_check,
    read_answer,
    run_tool_loop,
)

DEFAULT_COUNT = 3
DEFAULT_TEMPERATURE = 0.7
# 工具轮最多两轮（**到上限就终止**，不再"收工具逼作答"）。
MAX_TOOL_ROUNDS = 2
# 这条链最终答案要长什么样（原生工具下，答案是模型最后那条消息）
ANSWER_HINT = (
    "最终答案就是那份候选回复 json：{\"suggestions\": [{\"text\": \"要发出去的话\", "
    "\"why\": \"为什么这么回\"}], \"refusal\": \"要否决的说法就写这儿（没有就留空）\"}"
)


class LlmReplyAdvisor:
    """只依赖 LlmClient 端口，换模型不用动这里。"""

    def __init__(
        self,
        client: LlmClient,
        *,
        temperature: float = DEFAULT_TEMPERATURE,
        max_turns: int = MAX_TOOL_ROUNDS,
    ) -> None:
        self._client = client
        self._temperature = temperature
        self._max_turns = max_turns

    @property
    def model(self) -> str:
        return self._client.model

    def suggest(
        self,
        brief: ReplyBrief,
        *,
        count: int = DEFAULT_COUNT,
        tools: Sequence[ReplyTool] = (),
        on_tool: Callable[[ToolTrace], None] | None = None,
    ) -> ReplyDraft:
        """写候选回复。**循环是共用的那套**（`tool_loop.py`）：原生 function calling，
        到上限终止，同一个查法挡回去。

        **没有工具也走同一条路**：模型最后那条消息就是候选 json。
        """
        def report_tool(run: ToolRun) -> None:
            # **每跑完一个就报**（循环里回调）：入口拿它发"正在查记录"的进度。
            # 以前是等 `run_tool_loop` 全跑完再把 traces 回放一遍 —— 那时候答案
            # 已经好了，这条进度就成了一句话的事后通知。
            if on_tool is not None:
                on_tool(_tool_trace(run))

        result = run_tool_loop(
            self._client,
            system=build_reply_system(count),
            user=build_reply_user(brief),
            tools=tools,
            max_turns=self._max_turns,
            temperature=self._temperature,
            purpose=f"reply:{brief.contact or brief.asked_for or brief.session_id}",
            answer_hint=ANSWER_HINT,
            on_tool=report_tool if on_tool is not None else None,
            # 最终那份必须是 json：读不出来就让循环重问一次（跟以前一个口径）
            answer_check=json_answer_check(_parse_json_object),
        )
        traces = tuple(_tool_trace(run) for run in result.tool_runs)
        model_calls = tuple(
            _model_trace(
                round=item.round,
                final=item.action == ACTION_FINISH,
                tools_offered=bool(tools),
                # **只有最后那份答案是 json**；工具轮走的是原生调用，不是"只回 JSON"
                json_mode=item.action == ACTION_FINISH,
                elapsed_ms=item.elapsed_ms,
                tool_calls=item.calls,
                note=item.note,
            )
            for item in result.rounds
        )
        content, error, warnings = read_answer(result)
        if not result.action and result.error:
            # **电路上的失败**（调用不通 / 超时 / 429）照旧往上抛 —— 用例那边有一处
            # 专门写"模型调用失败：…"的兜底，在这里吞掉的话那句就没人写了
            raise LlmError(result.error)
        if result.action != ACTION_FINISH:
            # **模型自己说做不下去 / 用到上限被终止**：这是有意的结果，不是崩溃。
            # 不给建议，但把这一轮的工具记录和原因都带回去（后台要看得到它查了什么）。
            notes = [*warnings, error or "模型这一轮没给出建议"]
            return ReplyDraft(tool_calls=traces, model_calls=model_calls,
                              warnings=tuple(notes))
        return self._parse(content, count, traces, warnings, model_calls)

    def _parse(
        self,
        text: str,
        count: int,
        traces: Sequence[ToolTrace],
        warnings: Sequence[str],
        model_calls: Sequence[ModelTrace] = (),
    ) -> ReplyDraft:
        data = _parse_json_object(text)
        return ReplyDraft(
            suggestions=_parse_suggestions(data.get("suggestions"), count),
            refusal=str(data.get("refusal") or "").strip(),
            tool_calls=tuple(traces),
            model_calls=tuple(model_calls),
            warnings=tuple(warnings),
        )


def _tool_trace(run: ToolRun) -> ToolTrace:
    """共用的 `ToolRun` → 这条链的 `ToolTrace`（后台那张"它查了什么"的表）。"""
    return ToolTrace(
        round=run.round,
        name=run.name,
        arguments=dict(run.arguments),
        returned=len(run.items),
        elapsed_ms=run.elapsed_ms,
        error=run.error,
        # 被"重复检测"挡回去的那些也要看得见：note 里写着"这个查法问过了"
        note=run.note or run.refused,
        items=run.items,
        counts=run.counts,
    )


def _model_trace(
    *,
    round: int,
    final: bool,
    tools_offered: bool,
    json_mode: bool,
    elapsed_ms: int,
    tool_calls: int = 0,
    note: str = "",
) -> ModelTrace:
    """一轮模型调用的记录（后台「调用链」按它摆）。

    耗时**直接从循环那轮的记录里拿**（`AgentRound.elapsed_ms`）—— 以前这里自己
    拿一个 `started` 现算，换上新协议之后那个起点只能靠调用方传，传错一个就少一截。
    """
    return ModelTrace(
        round=round,
        final=final,
        tools_offered=tools_offered,
        json_mode=json_mode,
        elapsed_ms=elapsed_ms,
        tool_calls=tool_calls,
        note=note,
    )


def _parse_json_object(text: str) -> dict:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```")[1] if "```" in cleaned[3:] else cleaned[3:]
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
    cleaned = cleaned.strip().rstrip("`").strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise LlmError(f"模型返回不是合法 json: {error}; 原文前 200 字: {text[:200]!r}") from error
    if not isinstance(data, dict):
        raise LlmError(f"期望 json 对象，得到 {type(data).__name__}")
    return data


def _parse_suggestions(raw: object, count: int) -> tuple[Suggestion, ...]:
    if not isinstance(raw, list):
        return ()
    picked: list[Suggestion] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):          # 模型偶尔直接给字符串数组
            text, why = item, ""
        elif isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            why = str(item.get("why") or "").strip()
        else:
            continue
        text = text.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        picked.append(Suggestion(text=text, why=why))
        if len(picked) >= count:
            break
    return tuple(picked)


__all__ = ["DEFAULT_COUNT", "LlmReplyAdvisor"]
