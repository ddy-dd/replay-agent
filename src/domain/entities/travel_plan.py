# src/domain/entities/travel_plan.py
"""一份行程 —— 模型排出来的东西，校验器的输入。

**为什么“一天几个点”要写成实体、而不是直接拿模型那段 json 用下去**：json 里的字段
是别人给什么就有什么（少一个键、把数字写成字符串、`days` 变成一个对象都会发生），
而校验器要按字段判"这天排不排得下"。先落成实体，坏字段在**解析那一步**就被挡掉，
校验器和渲染器拿到的永远是同一套形状。

**两处刻意的空**：

- `TravelStop.open_time` / `price` 空着 = **不知道**（跟 `Poi` 那边一个口径）。
  模型抄地图的数就抄，地图没给就留空 —— 校验器正是按"你写了个地图没给过的营业时间"
  来抓编造的。
- `TravelStop.arrive`（几点到）允许空：**排不出时刻也是常态**（用户只说"三天"），
  空着只是"没法核对营业时间"，不算错。

天数、日期、`day` 的连续性由校验器管，这一层只管"字段读得出来"。
"""

from __future__ import annotations

from dataclasses import dataclass

# 这个点儿是干嘛的。写死这几档 —— 校验器要按它挑"住宿不该算进白天那几个点"这类事。
STOP_SIGHT = "sight"
STOP_FOOD = "food"
STOP_STAY = "stay"
STOP_TRANSIT = "transit"
STOP_OTHER = "other"
STOP_KINDS: tuple[str, ...] = (STOP_SIGHT, STOP_FOOD, STOP_STAY, STOP_TRANSIT, STOP_OTHER)

# 这一趟是**几个人**的。两个地方用它，必须是同一个数：
#   排行程的 prompt（「你在给 N 个人排一次出行的行程」）
#   预算校验（地图给的票价是**单价**，不乘人数会少算一半 —— 2026-11-01 修）
PARTY_SIZE = 2


@dataclass(frozen=True)
class TravelStop:
    """行程里的一个点。`travel_minutes` 是**从上一个点过来**要多久（第一个点是 0）。"""

    name: str
    kind: str = STOP_SIGHT
    arrive: str = ""              # "10:30"；空 = 没排时刻
    visit_minutes: int = 0
    travel_minutes: int = 0
    travel_mode: str = ""
    open_time: str = ""           # 地图给的营业时间原文；空 = 不知道
    price: str = ""               # 地图给的票价原文；空 = 不知道
    note: str = ""

    @property
    def minutes(self) -> int:
        """这个点占掉的时间（不含路上的）。"""
        return max(self.visit_minutes, 0)


@dataclass(frozen=True)
class TravelDay:
    """一天。`stops` 按去玩的顺序摆。"""

    day: int
    date: str = ""                # "2026-11-01"；空 = 没定日子
    area: str = ""                # 这天主要在哪一带
    stops: tuple[TravelStop, ...] = ()
    stay: str = ""                # 晚上住哪片（可以空：当天来回）
    note: str = ""

    @property
    def travel_minutes(self) -> int:
        return sum(stop.travel_minutes for stop in self.stops)

    @property
    def busy_minutes(self) -> int:
        """在玩 + 在路上。**第一个点的通勤也算进去**（从住的地方/车站过去也要时间）。"""
        return sum(stop.minutes for stop in self.stops) + self.travel_minutes


@dataclass(frozen=True)
class TravelPlan:
    """一次行程。`origin` / `destination` 是地名（不是坐标，坐标在地图那本账里）。"""

    origin: str = ""
    destination: str = ""
    days: tuple[TravelDay, ...] = ()
    budget: str = ""
    assumptions: tuple[str, ...] = ()   # 明说了的假设（"按白天出门算"这种）
    unknown: tuple[str, ...] = ()       # 没依据、这一版说不出来的
    failed: bool = False                # 模型没排成（挂了 / 返回不合法）
    raw: str = ""                       # 模型原样那段 json（回查用，不进 prompt）

    @property
    def ok(self) -> bool:
        return bool(self.days) and any(day.stops for day in self.days)

    @property
    def stop_count(self) -> int:
        return sum(len(day.stops) for day in self.days)

    def day(self, number: int) -> TravelDay | None:
        return next((item for item in self.days if item.day == number), None)


__all__ = [
    "STOP_FOOD",
    "STOP_KINDS",
    "STOP_OTHER",
    "STOP_SIGHT",
    "STOP_STAY",
    "STOP_TRANSIT",
    "TravelDay",
    "TravelPlan",
    "TravelStop",
]
