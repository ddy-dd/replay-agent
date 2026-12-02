# src/infrastructure/adapters/llm/travel_planner.py
"""排行程 —— `TravelPlanner` 端口的实现：工具循环 + 把返回的 json 读成 `TravelPlan`。

两件事：

1. **跑工具循环**（复用 `adapters/llm/tool_loop.py`，回复链那条也是它）：模型自己决定
   要查哪几个地方、哪几段路，最多 `MAX_ROUNDS` 轮；到上限就终止，不再"收工具逼它作答"。
2. **读回来的 json**（`_parse_plan`）：一律**往保守那侧兜** —— 不是字典的项丢掉、
   数字读不出来当 0、`kind` 认不出按名字猜一档。**不编、不补、不猜地名**：
   校验器要抓的就是"模型编了个地图没给过的数"，这里替它填上，那条线就白设了。

**修复用同一个类**：`repair()` 换一套 prompt、把上一版和问题清单摆进去，仍然是
一次工具循环（**缓存会让重复的查询基本免费**）—— 只改被点到的地方这条纪律写在
system 里。
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import datetime

from src.application.dtos.map_result import MODES, QUOTA_WORDS
from src.application.dtos.travel_result import TravelBrief
from src.application.ports.llm_client import LlmClient, LlmError
from src.application.ports.travel_planner import TravelPlanDraft
from src.domain.entities.travel_plan import (
    STOP_FOOD,
    STOP_KINDS,
    STOP_OTHER,
    STOP_SIGHT,
    STOP_STAY,
    STOP_TRANSIT,
    TravelDay,
    TravelPlan,
    TravelStop,
)
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.adapters.llm.prompt_templates import (
    build_travel_plan_system,
    build_travel_plan_user,
    build_travel_repair_system,
    build_travel_repair_user,
)
from src.infrastructure.adapters.llm.tool_loop import (
    ACTION_ERROR,
    ACTION_FINISH,
    LoopResult,
    json_answer_check,
    run_tool_loop,
)

PURPOSE_PLAN = "travel:plan"
PURPOSE_REPAIR = "travel:repair"
# 排行程要一点想象力（行程怎么写、哪儿顺路），但**不许离材料太远** —— 用比抽事实
# 高一点、比写回复低一点的那档。
DEFAULT_TEMPERATURE = 0.3
# 最多几轮工具调用（**到上限就终止**，不再"收工具逼作答"——那一手会让模型把调用
# 写成正文）。**6 轮**（2026-10-23 改，原来 4）：一轮能塞几个调用**是模型说了算**的 ——
# deepseek-flash 一轮能给 8~12 个，4 轮够；qwen3.8-flash 一轮只给 4~6 个，
# 排一次两天的行程要 5 轮起步，第 5 轮还在要工具就被终止了（真跑连着挂两次）。
# 你最初定的就是"4~6 轮"，取上限。
MAX_TURNS = 6
# 修复那一轮：**2 轮就够**（它该拿已有的数据改，不是重新查一遍）。6 轮会让一次修复
# 也去跑十几段路 —— 真跑里修复花了 3 轮、没改好，还多烧了一堆地图调用。
REPAIR_TURNS = 2
# 解析时的防呆上限（校验器那边另有一把"一天最多 4 个点"的尺子，这是防一份 json 撑爆）
MAX_STOPS_PARSED = 16
MAX_TEXT_ITEMS = 8
# 这一条链最终答案要长什么样（放进任务那段，不然模型不知道最后该写啥）
ANSWER_HINT = (
    "最终答案就是那份行程 json 本身（origin / destination / days / budget / assumptions / "
    "unknown）。**不要**在外面再包一层，也不要写解释。"
)


class LlmTravelPlanner:
    """只依赖 LlmClient 端口，换模型不用动这里。"""

    def __init__(
        self,
        client: LlmClient,
        *,
        temperature: float = DEFAULT_TEMPERATURE,
        max_turns: int = MAX_TURNS,
    ) -> None:
        self._client = client
        self._temperature = temperature
        self._max_turns = max_turns

    @property
    def model(self) -> str:
        return self._client.model

    # ---- 排 ----

    def plan(
        self,
        *,
        brief: TravelBrief | None,
        request: str,
        context: str = "",
        days: int,
        origin: str,
        destination: str,
        tools: Sequence[object],
        now: datetime | None = None,
    ) -> TravelPlanDraft:
        return self._run(
            purpose=PURPOSE_PLAN,
            system=build_travel_plan_system(),
            user=build_travel_plan_user(
                brief, request=request, context=context, days=days, origin=origin,
                destination=destination, today=now,
            ),
            tools=tools,
            answer_hint=ANSWER_HINT,
        )

    # ---- 改 ----

    def repair(
        self,
        *,
        plan: TravelPlan,
        issues: str,
        request: str,
        context: str = "",
        tools: Sequence[object],
        now: datetime | None = None,
    ) -> TravelPlanDraft:
        """按问题清单改一版。

        **把上一版原样（`plan.raw`，模型当时写的那段 json）塞回去**：用我们解析过的
        实体再序列化一遍的话，模型不认识的字段（它自己写的备注之类）会悄悄消失，
        而"改一处、别动别的"正是靠它认得出原样。
        """
        return self._run(
            purpose=PURPOSE_REPAIR,
            system=build_travel_repair_system(),
            user=build_travel_repair_user(
                plan_json=plan.raw or "{}", issues=issues, request=request,
                context=context,
            ),
            tools=tools,
            answer_hint=ANSWER_HINT,
            max_turns=REPAIR_TURNS,
        )

    # ---- 内部 ----

    def _run(
        self, *, purpose: str, system: str, user: str, tools: Sequence[object],
        answer_hint: str, max_turns: int | None = None,
    ) -> TravelPlanDraft:
        started = time.monotonic()
        result = run_tool_loop(
            self._client,
            system=system,
            user=user,
            tools=tools,
            max_turns=max_turns if max_turns is not None else self._max_turns,
            temperature=self._temperature,
            purpose=purpose,
            answer_hint=answer_hint,
            # 最终那份必须是 json：读不出来就让循环重问一次（跟以前一个口径）
            answer_check=json_answer_check(OpenAiCompatibleLlmClient._parse_json),
        )
        return _draft(result, self.model, started)


def _draft(result: LoopResult, model: str, started: float) -> TravelPlanDraft:
    elapsed = int((time.monotonic() - started) * 1000)
    warnings: list[str] = list(result.warnings)
    rounds = len(result.rounds)
    if result.error:
        # 电路上的失败（调用挂了 / 没跑成）—— 跟"排出来是空的"是两回事
        return TravelPlanDraft(
            model=model, elapsed_ms=elapsed, rounds=rounds,
            warnings=tuple([*warnings, f"模型没排成：{result.error}"]), failed=True,
        )
    if result.action == ACTION_ERROR:
        # 模型自己说做不下去 / 用到上限被终止 —— **有意的结果**，但要如实报"这一版没行程"
        reason = result.reason or "模型说这一轮排不了"
        return TravelPlanDraft(
            plan=TravelPlan(raw=result.content),
            model=model, elapsed_ms=elapsed, rounds=rounds,
            warnings=tuple([*warnings, reason]), failed=True,
        )
    if result.action != ACTION_FINISH:
        return TravelPlanDraft(
            model=model, elapsed_ms=elapsed, rounds=rounds,
            warnings=tuple([*warnings, "模型没落到任何状态，这一轮作废"]), failed=True,
        )
    try:
        data = OpenAiCompatibleLlmClient._parse_json(result.content)
    except LlmError as error:
        return TravelPlanDraft(
            plan=TravelPlan(raw=result.content),
            model=model, elapsed_ms=elapsed, rounds=rounds,
            warnings=tuple([*warnings, f"模型返回的行程读不出来：{error}"]), failed=True,
        )
    plan = _parse_plan(data, raw=result.content)
    if not plan.ok:
        warnings.append("模型这次没排出任何一天 —— 材料或要求可能不够")
    if not result.tool_runs:
        warnings.append("一次地图都没查（行程里的地方和时间没有出处）")
    elif any(run.error for run in result.tool_runs):
        # **额度挡回去的不叫"地图调用失败"**：它没出门，也不是高德挂了。
        # 两类分开说，不然看的人会去查地图服务（2026-10-27 真跑又见到一次）。
        errors = [f"{run.name}: {run.error}" for run in result.tool_runs if run.error]
        quota = [item for item in errors if any(word in item for word in QUOTA_WORDS)]
        real = [item for item in errors if item not in quota]
        if real:
            warnings.append("有地图调用失败：" + "；".join(real[:3]))
        if quota:
            warnings.append(
                f"{len(quota)} 次地图查询被额度挡回去了（这一趟的搜索/查路上限用完了，不是地图挂了）"
            )
    return TravelPlanDraft(
        plan=plan, model=model, elapsed_ms=elapsed, rounds=rounds,
        warnings=tuple(warnings),
    )


def _parse_plan(data: dict, *, raw: str = "") -> TravelPlan:
    return TravelPlan(
        origin=str(data.get("origin") or "").strip(),
        destination=str(data.get("destination") or "").strip(),
        days=_days(data.get("days")),
        budget=str(data.get("budget") or "").strip(),
        assumptions=_texts(data.get("assumptions")),
        unknown=_texts(data.get("unknown")),
        raw=raw,
    )


def _days(raw: object) -> tuple[TravelDay, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[TravelDay] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        out.append(
            TravelDay(
                # 编号读不出来就按顺序给一个 —— 校验器要按它判"天数对不对"
                day=_int(item.get("day"), default=index + 1, low=1, high=99),
                date=str(item.get("date") or "").strip(),
                area=str(item.get("area") or "").strip(),
                stops=_stops(item.get("stops")),
                stay=str(item.get("stay") or "").strip(),
                note=str(item.get("note") or "").strip(),
            )
        )
    return tuple(out)


def _stops(raw: object) -> tuple[TravelStop, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[TravelStop] = []
    for item in raw[:MAX_STOPS_PARSED]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        out.append(
            TravelStop(
                name=name,
                kind=_kind(item.get("kind"), name),
                arrive=_clock_text(item.get("arrive")),
                visit_minutes=_int(item.get("visit_minutes"), default=0, low=0, high=24 * 60),
                travel_minutes=_int(item.get("travel_minutes"), default=0, low=0, high=24 * 60),
                travel_mode=_mode(item.get("travel_mode")),
                open_time=str(item.get("open_time") or "").strip(),
                price=str(item.get("price") or "").strip(),
                note=str(item.get("note") or "").strip(),
            )
        )
    return tuple(out)


_KIND_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (STOP_STAY, ("住宿", "酒店", "民宿", "旅馆")),
    (STOP_TRANSIT, ("车站", "机场", "高铁", "地铁")),
    (STOP_FOOD, ("吃", "餐", "美食", "小吃", "饭")),
)


def _kind(raw: object, name: str) -> str:
    """`kind` 认不出来就按名字猜一档 —— **猜的是分类，不是捏造内容**。

    中文分类（"风景名胜;公园"）和拼错的英文都从这儿走：落成 `sight`（最常见的那个）
    比落成 `other` 好，因为校验器要用它算"一天几个点"。
    """
    text = str(raw or "").strip().lower()
    if text in STOP_KINDS:
        return text
    for kind, words in _KIND_WORDS:
        if any(word in text for word in words):
            return kind
    for kind, words in _KIND_WORDS:
        if any(word in name for word in words):
            return kind
    return STOP_SIGHT if text else STOP_OTHER


def _mode(raw: object) -> str:
    """出行方式只认地图那四个词；认不出来留空（空着就是"没说"，不替它挑一个）。"""
    text = str(raw or "").strip().lower()
    return text if text in MODES else ""


def _clock_text(raw: object) -> str:
    """"10:30" 原样留；"10点30" 这种也尽量救回来；读不出来就空着（不猜）。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    match = re.match(r"^(\d{1,2})\s*[:：点]\s*(\d{1,2})?", text)
    if not match:
        return ""
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return ""
    return f"{hour:02d}:{minute:02d}"


def _int(raw: object, *, default: int, low: int, high: int) -> int:
    try:
        value = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default
    return max(low, min(value, high))


def _texts(raw: object) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    out = [str(item).strip() for item in raw if isinstance(item, (str, int, float))]
    return tuple(text for text in out if text)[:MAX_TEXT_ITEMS]


__all__ = [
    "ANSWER_HINT",
    "DEFAULT_TEMPERATURE",
    "MAX_TURNS",
    "REPAIR_TURNS",
    "PURPOSE_PLAN",
    "PURPOSE_REPAIR",
    "LlmTravelPlanner",
]
