# src/application/use_cases/travel_validation.py
"""行程的**确定性校验** —— 不调模型、不花钱、可复现。

**为什么要有这一层。** 行程是模型排的，它最常见的错不是"想不到"，而是**排得离谱
还说得理直气壮**：一天塞五个点、上午在南京下午在杭州、把没拿到营业时间的馆子写成
"10 点开门"、拿一段自己估的通勤时间当地图给的。**让模型自查没用** —— 它基本都说
没问题。所以这些错得用代码抓：有数就对数，没数就说"不知道"。

**它对的是"这一轮地图真回过什么"（`MapLedger`），不是模型写的数。** 模型在行程里
写"打车 40 分钟"，这一格就去账本里翻"那段路真回的是多少"；翻不到就说这段没查过。
账本是空的（一次地图都没调成），它就明说"这一版一个数都核不了" —— 而不是假装
校验过了。

**为什么不在 `domain/services/`**：它要读地图那本账，而账本和 POI/路线是 application
的 DTO；domain 不许 import application（这一条在这个仓库里是硬的）。规则本身是纯的、
没有 I/O，放在链自己这一层就够了。

**阈值是尺子，写死在这里**（2026-10-23 你点头的那组）：一天最多 4 个点、在玩 + 在
路上不超过 10 小时、单程通勤超过 90 分钟算太赶。要改就改这三个常量，别在别处再写一份。

**分档：`high` 才触发修复**，`low` 是"如实说出来但不值得再花一次调用"。校验跑完
还不过就带着 warnings 返回，**不无限反思**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from src.application.dtos.map_result import MapLedger, Poi, Route
from src.domain.entities.travel_plan import (
    PARTY_SIZE,
    STOP_STAY,
    STOP_TRANSIT,
    TravelDay,
    TravelPlan,
    TravelStop,
)

# ---- 那把尺子（阈值就这三行，改这里就够了）----
MAX_STOPS_PER_DAY = 4          # 一天最多几个"要去的地方"（住宿、车站不算）
MAX_BUSY_MINUTES = 10 * 60     # 在玩 + 在路上，一天最多 10 小时
LONG_LEG_MINUTES = 90          # 单程通勤超过一个半小时 = 太赶
# 模型写的通勤时间跟地图回的差到这个程度，就当它自己改过（差 20 分钟以内不算）
TRAVEL_SLACK_RATIO = 0.5
TRAVEL_SLACK_MINUTES = 20

HIGH = "high"
LOW = "low"
# 一次最多报这么多条 —— 报 30 条没人看得完，修复那一轮也塞不下
MAX_ISSUES = 12

# 天气那几天的预报窗口（高德实测是今天 + 3 天 = 4 天）
FORECAST_DAYS = 4
# **"替你办好了"这一类话** —— 地图只给了地名和票价，没有房态、没有余票，写这些
# 就是拿别人的钱和行程赌一句没根据的话。**显式小名单，见到新的就往这儿加**。
PROMISE_WORDS: tuple[str, ...] = (
    "已帮你订", "帮你订好", "已订好", "已经订好", "订好了房", "房间留好",
    "房价约", "房价大概", "含早", "有房", "确保有房", "保证有房",
    "不用预约", "无需预约", "免预约", "可以现场买票", "现场买票", "余票充足",
)


@dataclass(frozen=True)
class TravelIssue:
    """一条问题。`hint` 是给修复那一轮看的动作建议（不是给用户的话）。"""

    code: str
    severity: str
    message: str
    day: int = 0
    hint: str = ""

    @property
    def high(self) -> bool:
        return self.severity == HIGH

    def line(self) -> str:
        where = f"第 {self.day} 天：" if self.day else ""
        return f"[{self.severity}] {where}{self.message}"

    def to_detail(self) -> dict[str, object]:
        return {
            "code": self.code,
            "severity": self.severity,
            "day": self.day,
            "message": self.message,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class ValidationReport:
    """校验结果。`checks` 记着**到底对了几样** —— 全 0 就是"什么都没核到"。"""

    issues: tuple[TravelIssue, ...] = ()
    checks: dict[str, int] = field(default_factory=dict)

    @property
    def high(self) -> tuple[TravelIssue, ...]:
        return tuple(issue for issue in self.issues if issue.high)

    @property
    def ok(self) -> bool:
        """没有 high 就算过（low 是提示，不值得再花一次调用）。"""
        return not self.high

    def to_prompt(self) -> str:
        """给修复那一轮的清单 —— 只摆问题，不重述整份行程。"""
        lines = [issue.line() + (f"（{issue.hint}）" if issue.hint else "") for issue in self.issues]
        return "\n".join(lines)

    def to_detail(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "checks": dict(self.checks),
            "issues": [issue.to_detail() for issue in self.issues],
        }


def validate_plan(
    plan: TravelPlan,
    *,
    ledger: MapLedger | None = None,
    request: str = "",
    budget_text: str = "",
    want_days: int = 0,
    today: date | None = None,
) -> ValidationReport:
    """把一份行程对着尺子和地图那本账过一遍。**只看，不改。**"""
    issues: list[TravelIssue] = []
    checks: dict[str, int] = {
        "days": 0,
        "stops": 0,
        "pois_known": 0,
        "legs_checked": 0,
        "legs_unverified": 0,
        "open_times": 0,
        "prices": 0,
        "map_calls": sum((ledger.calls if ledger else {}).values()),
    }
    map_ready = ledger is not None and checks["map_calls"] > 0

    if not plan.ok:
        return ValidationReport(
            issues=(
                TravelIssue(
                    code="empty_plan",
                    severity=HIGH,
                    message="这份行程一天都没排出来",
                    hint="按材料排完整的天数，每天写清去处和时间",
                ),
            ),
            checks=checks,
        )

    if not map_ready:
        issues.append(
            TravelIssue(
                code="no_map",
                severity=HIGH,
                message="这一版一次地图都没查成，行程里的地名和时间都没有出处",
                hint="先用 geocode / search_poi / plan_route 确认每个地方和每段路，再排",
            )
        )

    _check_days(plan, issues, checks, want_days=want_days)
    for day in plan.days:
        _check_day(day, plan, ledger, issues, checks, map_ready=map_ready)
    _check_weather(plan, ledger, issues, checks, today=today or date.today())
    _check_budget(plan, request, issues, checks, budget_text=budget_text)
    _check_promises(plan, issues)

    return ValidationReport(issues=tuple(_trim(issues)), checks=checks)


# ---------------------------------------------------------------- 各条规则


def _check_days(
    plan: TravelPlan, issues: list[TravelIssue], checks: dict[str, int], *, want_days: int
) -> None:
    checks["days"] = len(plan.days)
    numbers = [day.day for day in plan.days]
    if want_days and len(plan.days) != want_days:
        issues.append(
            TravelIssue(
                code="days_mismatch",
                severity=HIGH,
                message=f"说好 {want_days} 天，排了 {len(plan.days)} 天",
                hint=f"只排 {want_days} 天，多出来的内容并进这 {want_days} 天里",
            )
        )
    if sorted(numbers) != list(range(1, len(numbers) + 1)):
        issues.append(
            TravelIssue(
                code="day_numbering",
                severity=HIGH,
                message=f"天数的编号是 {numbers}，该是从 1 开始连着排",
                hint="重新编号：day 从 1 到天数，一天一个",
            )
        )
    _check_dates(plan, issues)


def _check_dates(plan: TravelPlan, issues: list[TravelIssue]) -> None:
    """写了日期就要求连着 —— 不写日期是允许的（用户只说"三天"）。

    但"写了、却一个都读不出来"不能静默放过（2026-11-02）：那样后面按日期核天气、
    核闭馆日全都悄悄跳过，报告上却写着"校验过了"。这里如实说一句。
    """
    written = [day for day in plan.days if (day.date or "").strip()]
    if not written:
        return
    parsed = [(_parse_day(day.date), day) for day in plan.days]
    if not any(when for when, _day in parsed):
        issues.append(
            TravelIssue(
                code="date_unreadable",
                severity=LOW,
                message=(
                    f"{len(written)} 天都写了日期，但一个也读不出来（第一个是"
                    f"「{written[0].date}」）—— 那边的天气和闭馆日都核不了"
                ),
                hint="日期写 yyyy-mm-dd，或者整段都不写日期",
            )
        )
        return
    for index, (when, day) in enumerate(parsed):
        if when is None:
            issues.append(
                TravelIssue(
                    code="date_invalid",
                    severity=LOW,
                    day=day.day,
                    message=f"日期「{day.date}」读不出来",
                    hint="日期写 yyyy-mm-dd，或者整段都不写日期",
                )
            )
            continue
        if index and parsed[index - 1][0] is not None:
            gap = (when - parsed[index - 1][0]).days
            if gap != 1:
                issues.append(
                    TravelIssue(
                        code="date_gap",
                        severity=LOW,
                        day=day.day,
                        message=f"第 {day.day} 天的日期跟前一天隔了 {gap} 天",
                        hint="日期按天连着排",
                    )
                )


def _check_day(
    day: TravelDay,
    plan: TravelPlan,
    ledger: MapLedger | None,
    issues: list[TravelIssue],
    checks: dict[str, int],
    *,
    map_ready: bool,
) -> None:
    checks["stops"] += len(day.stops)
    if not day.stops:
        issues.append(
            TravelIssue(
                code="empty_day",
                severity=LOW,
                day=day.day,
                message="这天一个点都没排",
                hint="这天要么排上点，要么写明是赶路/返程",
            )
        )
        return

    pois = _poi_stops(day)
    if len(pois) > MAX_STOPS_PER_DAY:
        issues.append(
            TravelIssue(
                code="overpacked",
                severity=HIGH,
                day=day.day,
                message=f"这天排了 {len(pois)} 个点（一天最多 {MAX_STOPS_PER_DAY} 个）",
                hint=f"去掉或挪走 {len(pois) - MAX_STOPS_PER_DAY} 个，或者把它们分到别的天",
            )
        )

    busy, unverified = _busy_minutes(day, ledger)
    if busy > MAX_BUSY_MINUTES:
        issues.append(
            TravelIssue(
                code="too_long",
                severity=HIGH,
                day=day.day,
                message=f"这天在玩 + 在路上要 {_hours(busy)}，超过一天的 {_hours(MAX_BUSY_MINUTES)}",
                hint="挪走一个点，或者换成更近的去处",
            )
        )
    if unverified and map_ready:
        checks["legs_unverified"] += unverified
        issues.append(
            TravelIssue(
                code="unverified_travel",
                severity=LOW,
                day=day.day,
                message=f"有 {unverified} 段路这一轮没查过地图，时间是自己估的",
                hint="用 plan_route 查一下这几段",
            )
        )

    _check_names(day, issues)
    for index, stop in enumerate(day.stops):
        previous = day.stops[index - 1] if index else None
        _check_leg(previous, stop, ledger, issues, checks)
        known = ledger.poi(stop.name) if ledger else None
        on_map = known is not None or bool(ledger and ledger.point(stop.name))
        if on_map:
            checks["pois_known"] += 1
        elif map_ready and stop.kind not in {STOP_STAY, STOP_TRANSIT}:
            # 没查过的地方 —— 这正是"编一个听着像的景区名"那一类
            issues.append(
                TravelIssue(
                    code="unverified_poi",
                    severity=HIGH,
                    day=day.day,
                    message=f"「{stop.name}」这一轮没查过地图，这个点不知道存不存在",
                    hint="只排地图查回来的地方；要排别的就先 search_poi / geocode 确认",
                )
            )
        _check_open_time(stop, known, issues, checks, map_ready=map_ready, on_map=on_map,
                         date_text=day.date)
        _check_price(stop, known, issues, checks, on_map=on_map)


def _poi_stops(day: TravelDay) -> list[TravelStop]:
    """要数进"一天几个点"的那些 —— 住宿和车站不算。"""
    return [stop for stop in day.stops if stop.kind not in {STOP_STAY, STOP_TRANSIT}]


def _busy_minutes(day: TravelDay, ledger: MapLedger | None) -> tuple[int, int]:
    """这天的总耗时（**路上优先用地图真回的**）和"没查过的段数"。

    模型把通勤时间写小了是最常见的一招（"40 分钟"变"20 分钟"，一天就挤得下了），
    所以只要账本里有这段路，就拿账本的重算。
    """
    visit = sum(stop.minutes for stop in day.stops)
    travel = 0
    unverified = 0
    for index, stop in enumerate(day.stops):
        previous = day.stops[index - 1] if index else None
        real = _real_route(previous, stop, ledger) if previous is not None else None
        if real is None:
            travel += max(stop.travel_minutes, 0)
            if stop.travel_minutes:
                unverified += 1
        else:
            travel += real.minutes
    return visit + travel, unverified


def _real_route(
    previous: TravelStop | None, stop: TravelStop, ledger: MapLedger | None
) -> Route | None:
    if ledger is None or previous is None:
        return None
    mode = (stop.travel_mode or "").strip()
    if mode:
        return ledger.leg(previous.name, stop.name, mode)
    # 模型没写交通方式（典型是写了中文「公交/骑车」，解析时被清空）：**不能因此
    # 跳过核对**。以前固定回落成 driving，账本里只有 walking 就查不到 → 这一段
    # 变成"没核对"，模型只要省略 mode 就能把 100 分钟写成 20 分钟还不报。
    return ledger.any_leg(previous.name, stop.name)


def _check_leg(
    previous: TravelStop | None,
    stop: TravelStop,
    ledger: MapLedger | None,
    issues: list[TravelIssue],
    checks: dict[str, int],
) -> None:
    if previous is None:
        return
    real = _real_route(previous, stop, ledger)
    if real is None:
        return
    checks["legs_checked"] += 1
    if real.minutes > LONG_LEG_MINUTES:
        issues.append(
            TravelIssue(
                code="long_leg",
                severity=HIGH,
                message=f"「{previous.name}」到「{stop.name}」要 {real.minutes} 分钟（超过 {LONG_LEG_MINUTES} 分钟）",
                hint="换个更近的点，或者把这天拆开",
            )
        )
    slack = max(int(real.minutes * TRAVEL_SLACK_RATIO), TRAVEL_SLACK_MINUTES)
    if stop.travel_minutes and abs(stop.travel_minutes - real.minutes) > slack:
        issues.append(
            TravelIssue(
                code="fabricated_travel",
                severity=HIGH,
                message=(
                    f"「{previous.name}」到「{stop.name}」写的是 {stop.travel_minutes} 分钟，"
                    f"地图回的是 {real.minutes} 分钟"
                ),
                hint="通勤时间照地图的写，别改",
            )
        )


def _check_open_time(
    stop: TravelStop,
    known: Poi | None,
    issues: list[TravelIssue],
    checks: dict[str, int],
    *,
    map_ready: bool,
    on_map: bool,
    date_text: str = "",
) -> None:
    """营业时间**只认地图给的那份**：没给就不判（那是 unknown），写了个不一样的才判。

    **比的是"时段"，不是整串字**（2026-10-23 真跑改了）：高德给的是
    「周一 全天关闭；周二至周日 09:30-17:00 最晚进入16:30；每周一闭馆（法定节假日…）」
    这样一长串，模型缩写成「周一全天关闭；周二至周日 09:30-17:00」**是对的** ——
    按字符串比会把它判成"编造"，然后修复那一轮把整串抄回来，报告里就挂着一行
    又长又没用的营业时间。现在只要求：**模型写的时段都包含在地图给的时段里**。
    """
    real_open = (known.open_time if known else "").strip()
    written = (stop.open_time or "").strip()
    real_spans = _open_spans(real_open)
    written_spans = _open_spans(written)

    # **地图给的原串里没有具体时刻时，别拿"解析不出时段"当"没给到这个程度"**
    # （2026-11-01 修）：高德给「全天」时 `_open_spans` 是空集，模型照抄「全天」
    # 也被判成编造 —— 而它只能靠"留空"过关，修复轮抄原文怎么改都改不掉。
    # 只有"地图给的是没有时刻的一句说明、模型却写了个具体时段"才算编。
    if written and real_open:
        fabricated = bool(written_spans and real_spans and not written_spans <= real_spans) \
            or bool(written_spans and not real_spans)
    elif written and (map_ready and on_map):
        fabricated = True        # 地图压根没给过这家的营业时间
    else:
        fabricated = False
    if fabricated:
        issues.append(
            TravelIssue(
                code="fabricated_open_time",
                severity=HIGH,
                message=(
                    f"「{stop.name}」的营业时间写的是「{written}」，地图给的是「{real_open}」"
                    if real_open else
                    f"「{stop.name}」的营业时间地图没给过，你写的是「{written}」"
                ),
                hint="营业时间照地图给的抄",
            )
        )

    arrive = _parse_clock(stop.arrive)

    # 周几闭馆：地图原文里会写「周一 全天关闭」「每周一闭馆」，以前整段忽略 ——
    # 于是闭馆日照样能排进去，而且报告里一个字都没有。
    closed_days = _closed_weekdays(real_open)
    weekday = _weekday_of(date_text)
    if closed_days and weekday is not None and weekday in closed_days:
        issues.append(
            TravelIssue(
                code="closed",
                severity=HIGH,
                message=f"「{stop.name}」{_WEEKDAY_NAMES[weekday]}闭馆（地图：{real_open}）",
                hint="这天换个点，或者把日程挪开",
            )
        )

    # 「最晚进入 16:30」：到了也进不去，和"关门"一样要拦
    last_entry = _last_entry_minutes(real_open)
    if arrive is not None and last_entry is not None and arrive > last_entry:
        issues.append(
            TravelIssue(
                code="closed",
                severity=HIGH,
                message=(
                    f"「{stop.name}」最晚 {_clock(last_entry)} 能进，你排的是 {_clock(arrive)}"
                    f"（地图：{real_open}）"
                ),
                hint="早点到，或者换到前一天",
            )
        )

    span = _parse_open_range(real_open)
    if span is None:
        return
    if arrive is None:
        issues.append(
            TravelIssue(
                code="no_arrive",
                severity=LOW,
                message=f"「{stop.name}」没写几点到，营业时间（{real_open}）核不了",
                hint="给每个点写上到达时间",
            )
        )
        return
    start, end = span
    checks["open_times"] += 1
    if not start <= arrive <= end:
        issues.append(
            TravelIssue(
                code="closed",
                severity=HIGH,
                message=f"「{stop.name}」{_clock(arrive)} 到，它 {real_open} 开门",
                hint="挪到开门之后，或者换一个点",
            )
        )
    elif arrive + stop.minutes > end:
        issues.append(
            TravelIssue(
                code="closed",
                severity=HIGH,
                message=f"「{stop.name}」{_clock(arrive)} 到、待 {stop.minutes} 分钟，到 {_clock(end)} 它已经关了（{real_open}）",
                hint="早点到，或者缩短在这儿的停留",
            )
        )


def _check_price(
    stop: TravelStop,
    known: Poi | None,
    issues: list[TravelIssue],
    checks: dict[str, int],
    *,
    on_map: bool,
) -> None:
    """票价跟营业时间一个口径：地图给了就照抄，没给就别写。**"人均 50"这种也算编。**"""
    real_price = (known.price if known else "").strip()
    if not stop.price:
        return
    if not real_price and on_map:
        issues.append(
            TravelIssue(
                code="fabricated_price",
                severity=HIGH,
                message=f"「{stop.name}」的票价地图没给过，你写的是「{stop.price}」",
                hint="地图没给的价钱就留空 —— 预算那儿只说拿到的报价",
            )
        )
    elif real_price and _money_of_price(real_price) != _money_of_price(stop.price):
        issues.append(
            TravelIssue(
                code="fabricated_price",
                severity=HIGH,
                message=f"「{stop.name}」的票价写的是「{stop.price}」，地图给的是「{real_price}」",
                hint="票价照地图给的抄",
            )
        )
    if _money_of_price(real_price or stop.price) is not None:
        checks["prices"] += 1


def _check_names(day: TravelDay, issues: list[TravelIssue]) -> None:
    """一天里同一个地方去两次 —— 多半是来回折返。

    **住处和车站都不算**（住处 2026-10-23；车站 2026-11-02）：早上放行李、晚上
    回来是正常的；到达和离开同一个车站（「杭州东站」进、出都在那儿）更是正常 ——
    真跑那份行程就被这两条误报过。
    """
    seen: dict[str, int] = {}
    for stop in day.stops:
        if stop.kind in {STOP_STAY, STOP_TRANSIT}:
            continue
        seen[stop.name] = seen.get(stop.name, 0) + 1
    for name, count in seen.items():
        if count > 1:
            issues.append(
                TravelIssue(
                    code="backtrack",
                    severity=HIGH,
                    day=day.day,
                    message=f"「{name}」这天去了 {count} 次，像是在来回折返",
                    hint="把同一天的点按一片一片排，别折返",
                )
            )


def _check_weather(
    plan: TravelPlan,
    ledger: MapLedger | None,
    issues: list[TravelIssue],
    checks: dict[str, int],
    *,
    today: date,
) -> None:
    """有预报才看下雨；排到预报窗口之外的，如实说「临近再看」。

    `today` **不再参与判定**（2026-11-02）：窗口的尽头按地图真回的那几天算，
    行程日期和预报日期都是绝对日期。参数留着只是为了 `validate_plan` 的调用点稳定。
    """
    if ledger is None or not plan.destination:
        return
    forecast = _forecast_near(ledger, plan.destination)
    if not forecast:
        return
    checks["weather_days"] = len(forecast)
    window = {item.date: item for item in forecast}
    # 窗口的尽头**按地图真回的那几天算**，不按写死的 4 天（2026-11-02）：
    # 高德有时只回 3 天，那么第 4 天既没有预报、也不会被报成"超出窗口" ——
    # 于是"那几天别写具体天气"这句话从来没出现过。
    horizon = max((_parse_day(item.date) for item in forecast), default=None)
    far: list[int] = []
    for day in plan.days:
        when = _parse_day(day.date)
        if when is None:
            continue
        item = window.get(when.isoformat())
        if item is None:
            if horizon is not None and when > horizon:
                far.append(day.day)
            continue
        if any(word in (item.day_weather + item.night_weather) for word in ("雨", "雪")):
            issues.append(
                TravelIssue(
                    code="weather",
                    severity=LOW,
                    day=day.day,
                    message=f"{item.date} {item.day_weather}，那天是室外行程的话带伞",
                    hint="有雨的话把室外的点挪一挪，或者写上带伞",
                )
            )
    if far:
        tail = (
            f"只看得到 {horizon.isoformat()}" if horizon is not None
            else f"只看得到最近 {FORECAST_DAYS} 天"
        )
        issues.append(
            TravelIssue(
                code="weather_far",
                severity=LOW,
                message=f"第 {', '.join(str(number) for number in far)} 天超出预报窗口（{tail}），临近再看",
                hint="那几天别写具体天气",
            )
        )


def _forecast_near(ledger: MapLedger, destination: str) -> tuple:
    """目的地的预报：**精确匹配不上就按包含关系找**（2026-11-02）。

    目的地常写成「杭州西湖」「西湖区」，而天气工具记的是「杭州」——
    以前精确匹配不上就整段跳过，报告里看着"没有雨"，其实是根本没看过。
    """
    forecast = ledger.forecast(destination)
    if forecast:
        return forecast
    target = (destination or "").strip()
    if not target:
        return ()
    for city, days in ledger.weathers.items():
        if city and (city in target or target in city):
            return days
    return ()


def _check_promises(plan: TravelPlan, issues: list[TravelIssue]) -> None:
    """**"已经帮你订好/有房/不用预约"这类话一律拦下**（真跑里模型挺爱写）。

    只扫 `note` 和 `budget`，**不扫 `stay`（酒店名里就有"酒店"二字）**。宁可少拦
    （漏一句措辞没见过的），也不误伤"房价地图没给，订之前自己比价"这种老实话 ——
    后者正是我们要它写的。
    """
    texts: list[tuple[str, str]] = [("预算", plan.budget)] if plan.budget else []
    for day in plan.days:
        if day.note:
            texts.append((f"第 {day.day} 天", day.note))
        for stop in day.stops:
            if stop.note:
                texts.append((f"「{stop.name}」", stop.note))
    for where, text in texts:
        for word in PROMISE_WORDS:
            at = text.find(word)
            if at < 0:
                continue
            # **前面几个字里有否定就不算**：「不代表有房」「没给你订」正是我们要它写的
            # 那种老实话，跟「酒店有房」是两回事。四字以内够覆盖中文的习惯说法。
            if any(neg in text[max(at - 4, 0):at] for neg in _NEGATIONS):
                continue
            issues.append(
                TravelIssue(
                    code="promise",
                    severity=HIGH,
                    message=f"{where}里写了「{word}」—— 地图没有房态/余票，这话没依据",
                    hint="改成「地图没给房态，订之前自己确认」，别替人打包票",
                )
            )
            break


def _check_budget(
    plan: TravelPlan,
    request: str,
    issues: list[TravelIssue],
    checks: dict[str, int],
    *,
    budget_text: str = "",
) -> None:
    """有报价才核预算；一处报价都没有就说"核不了"（**不是"没问题"**）。

    `budget_text` 是**这一趟已经合并好的预算槽位**（`TravelSlots.budget`，新的盖旧的）。
    它比 `request` 更准：这一轮只说「三天」的时候，`request` 里没有预算，而槽位里有；
    反过来，这一轮改了预算，槽位里就是新的那个（`request` 里可能还夹着旧版的残留）。
    两个都读不出来才不核。
    """
    budget = parse_money(budget_text) if budget_text else None
    if budget is None:
        budget = parse_money(request)
    if budget is None:
        return
    prices = [
        value
        for value in (_money_of_price(stop.price) for day in plan.days for stop in day.stops)
        if value is not None
    ]
    checks["prices_known"] = len(prices)
    if not prices:
        issues.append(
            TravelIssue(
                code="budget_unknown",
                severity=LOW,
                message=f"你说的是 {_yuan(budget)}，但一个票价都没拿到（地图多数不给价格），预算核不了",
                hint="预算那儿写明「只算门票」，或者干脆别算",
            )
        )
        return
    unit_total = sum(prices)
    total = unit_total * PARTY_SIZE
    checks["budget_yuan"] = int(budget)
    checks["prices_yuan"] = int(total)
    if total > budget:
        issues.append(
            TravelIssue(
                code="budget",
                severity=HIGH,
                message=(
                    f"拿到的票价 {_yuan(unit_total)}/人 × {PARTY_SIZE} 人 = {_yuan(total)}，"
                    f"超过你说的 {_yuan(budget)}（还没算住和路费）"
                ),
                hint="去掉一两个收费的点，或者跟用户说清楚超了",
            )
        )


def _trim(issues: list[TravelIssue]) -> list[TravelIssue]:
    """high 全留，low 只留前几条 —— 一次报三十条没人看得完。"""
    if len(issues) <= MAX_ISSUES:
        return issues
    highs = [issue for issue in issues if issue.high]
    lows = [issue for issue in issues if not issue.high]
    room = max(MAX_ISSUES - len(highs), 0)
    return highs + lows[:room]


# ---------------------------------------------------------------- 小工具


def _parse_day(value: str) -> date | None:
    """只认带年份的 `YYYY-MM-DD` / `YYYY/MM/DD`。**不带年份的不猜** ——
    猜错年份会让"这天有没有雨"整个判错。"""
    text = (value or "").strip()
    for pattern in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


def _parse_clock(value: str) -> int | None:
    """"10:30" → 630（分钟）。读不出来就是 None。"""
    text = (value or "").strip()
    match = re.fullmatch(r"(\d{1,2})\s*[:：]\s*(\d{2})", text)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# 时段之间的横线**有好几种写法**（- ~ ～ － — – ﹣ 至 到）—— 只认 `-` 的话，
# 模型写「09:00–16:30」（en dash）就会被当成"没给时段"→ 误报成编造（真跑踩过）
_SPAN = re.compile(
    r"(\d{1,2}\s*[:：]\s*\d{2})\s*[-~～－—–﹣至到]\s*(\d{1,2}\s*[:：]\s*\d{2})"
)


def _open_spans(text: str) -> set[str]:
    """把营业时间里**所有时段**抠出来（「09:30-17:00」这种），星期几那些话不算。

    两边都归一成 `"HH:MM-HH:MM"` 的集合再比 —— 这样"缩写"和"换个写法"都不算错，
    只有**多写了一个地图没有的时段**才算。
    """
    spans: set[str] = set()
    for start, end in _SPAN.findall(text or ""):
        first, second = _parse_clock(start), _parse_clock(end)
        if first is not None and second is not None and second > first:
            spans.add(f"{_clock(first)}-{_clock(second)}")
    return spans


def _parse_open_range(text: str) -> tuple[int, int] | None:
    """「09:00-17:30」→ (540, 1050)。**读不出来就是不知道**（「全天」、只有一个时刻都算）。

    「全天」故意不当作 00:00-24:00：那是"没有限制"，拿它去判"到得太早"就成了
    瞎报。判不了就不判 —— 跟"没拿到营业时间"一个待遇。
    """
    found = re.findall(r"(\d{1,2}\s*[:：]\s*\d{2})", text or "")
    if len(found) < 2:
        return None
    start, end = _parse_clock(found[0]), _parse_clock(found[1])
    if start is None or end is None or end <= start:
        return None
    return start, end


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


# ---- 营业时间里的"星期几"和"最晚进入"（2026-11-01 补）----
#
# 高德给的原文长这样：
#     「周一 全天关闭；周二至周日 10:00-21:00 最晚进入20:00；每周一闭馆（法定节假日除外）」
# 以前整段只抠 HH:MM，星期几和"最晚进入"全被忽略 —— 于是**闭馆日照样排得进去**，
# 闭馆前最后一小时到也不报，而报告上写着"营业时间核过了"。

_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_WEEKDAY_DIGITS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5,
                   "日": 6, "天": 6, "七": 6}

# 只认"关闭/闭馆"那几种说法 —— 否则「周二至周日 10:00-21:00」里的"周二/周日"
# 会被当成闭馆日（这是这条正则最容易踩的坑）。
_CLOSED_WEEKDAY = re.compile(
    r"(?:每周|周|星期)\s*([一二三四五六日天])\s*(?:全天)?\s*(?:闭馆|关闭|不开放|休息)"
)
_LAST_ENTRY = re.compile(
    r"最晚\s*(?:进入|入园|入场|入馆)\s*[:：]?\s*(\d{1,2}\s*[:：]\s*\d{2})"
)


def _closed_weekdays(text: str) -> set[int]:
    """地图原文里"周几全天关闭/闭馆"的星期（0=周一）。"""
    days: set[int] = set()
    for mark in _CLOSED_WEEKDAY.findall(text or ""):
        index = _WEEKDAY_DIGITS.get(mark)
        if index is not None:
            days.add(index)
    return days


def _weekday_of(date_text: str) -> int | None:
    """日期文本 → 星期几（0=周一）。没写日期 / 写坏了 → None（不判）。"""
    try:
        return date.fromisoformat((date_text or "").strip()).weekday()
    except ValueError:
        return None


def _last_entry_minutes(text: str) -> int | None:
    """「最晚进入 16:30」→ 990。没这句话 → None。"""
    match = _LAST_ENTRY.search(text or "")
    return _parse_clock(match.group(1)) if match else None

# 命中"承诺"类词时，前面这几个字里有它就不算（否定句）
_NEGATIONS: tuple[str, ...] = ("不", "没", "未", "无", "别", "莫", "勿")

_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def parse_money(text: str) -> float | None:
    """从一句话里读出钱数。**读不出来就返回 None，绝不猜**。

    认得出这几种：「预算 2000」「预算两千」「预算两千五」「1.5 万」。
    「三天」「三四天」这种不带钱味的数字一律不算 —— 否则每个数字都成了预算，
    而虚高的预算会让"超支了"这条该报的不报。

    **数字后面跟着量词的不算钱**（2026-10-27 真跑 #124 踩过）：`"2 天，预算 2000"`
    以前会因为「预算」落在 `2` 后面四个字内而返回 **2 块**，校验就按 2 块去审。
    现在 `天/人/个/晚/号/点/月/年/次/分钟/小时/公里` 这些量词后面的数字直接跳过；
    钱味词也只看**前面**（`预算 2000` 对，`2 天，预算 2000` 里的 2 不对）。

    中文数字那条**要求连着钱味**：带「十/百/千/万」，且紧跟「元/块」或者紧挨着
    「预算/花/约/大概」。`[零一二三四五六七八九十百千万两]+` 整段扫的话，
    「预算两千，去三四天」会把末尾那个「四」也算进去（2400 而不是 2000）。
    """
    text = text or ""
    for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(万|千)?\s*(元|块)?", text):
        # 「2 天」「3 个人」「10 点」不是钱 —— 先看后面跟的是什么量词
        after = text[match.end() : match.end() + 2]
        if after.startswith(_MEASURE_AFTER):
            continue
        if match.group(2) or match.group(3) or _near_money(text, match.start()):
            value = float(match.group(1))
            if match.group(2) == "万":
                value *= 10000
            elif match.group(2) == "千":
                value *= 1000
            return value
    for match in re.finditer(r"[零一二三四五六七八九十百千万两]+", text):
        run = match.group(0)
        if not any(unit in run for unit in "十百千万"):
            continue
        after = text[match.end() : match.end() + 2]
        if after.startswith(("元", "块")) or _near_money(text, match.start()):
            return _cn_number(run)
    return None


# 数字后面跟这些，说明它量的是天数/人数/时间/距离，不是钱
_MEASURE_AFTER = (
    "天", "人", "个", "晚", "号", "点", "月", "年", "次",
    "分钟", "小时", "公里", "km", "米", "岁",
)
# 「钱味」词**只往前看**：`2 天，预算 2000` 里的「预算」在 2000 前面，不在 2 前面。
_MONEY_BEFORE = ("预算", "花", "约", "大概", "不超过", "最多", "人均", "一共", "总共")


def _near_money(text: str, start: int) -> bool:
    """这个数字**前面四个字以内**有钱味的词吗。"""
    before = text[max(start - 4, 0) : start]
    return any(word in before for word in _MONEY_BEFORE)


def _cn_number(text: str) -> float | None:
    """"两千五" → 2500。**只认最常见的写法**，读不准就返回 None。"""
    total = 0.0
    unit_seen = 0
    digit: int | None = None
    for char in text:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            total += (digit if digit is not None else 1) * unit
            unit_seen = unit
            digit = None
    if digit is not None and unit_seen:
        # 尾巴上还挂着一个数字：「两千五」= 2000 + 5×100
        total += digit * (unit_seen // 10)
    return total or None


def _money_of_price(text: str) -> float | None:
    """一条票价 → 数字。"免费"是 0，其余认阿拉伯数字，读不出来就算了。"""
    value = (text or "").strip()
    if not value:
        return None
    if "免费" in value:
        return 0.0
    match = re.search(r"(\d+(?:\.\d+)?)", value)
    return float(match.group(1)) if match else None


def _hours(minutes: int) -> str:
    return f"{minutes / 60:.1f} 小时".replace(".0 ", " ")


def _yuan(value: float) -> str:
    return f"{value:.0f} 块"


__all__ = [
    "FORECAST_DAYS",
    "HIGH",
    "LONG_LEG_MINUTES",
    "LOW",
    "MAX_BUSY_MINUTES",
    "MAX_ISSUES",
    "MAX_STOPS_PER_DAY",
    "TravelIssue",
    "ValidationReport",
    "parse_money",
    "validate_plan",
]
