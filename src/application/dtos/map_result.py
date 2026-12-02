# src/application/dtos/map_result.py
"""地图四个工具回来的东西 —— **归一化之后的**形状。

**为什么不把高德原始 json 喂给模型**（plan §6.2）：它的字段是给程序看的
（坐标是一串 `"120.1530,30.2870"`、评分埋在 `biz_ext.rating` 里、同一件事在不同
接口里叫不同名字）。直接塞进 prompt，模型要么读错、要么照着编一个人话数字。
这里统一成"一个地点 / 一个 POI / 一段路 / 一天的天气"，换地图供应商也不动上层。

**`Poi.open_time` 和 `Poi.price` 空着 = 不知道**，不是"没有营业时间"、更不是 0 元。
高德经常给不出来（酒店尤其没有实时房价），所以口径跟 brief 那边一样：拿到就写、
拿不到留空，**不许填个像样的数** —— 校验器判"编造"就是按这条。

**`MapLedger` 是这一轮的真账本**：地图工具每回一次就往里记一笔，校验器只认这里面
的数。模型在行程里写的"打车 40 分钟"到底是不是地图回的，靠它对；没有它，校验器
只能检查"计划自己跟自己一不一致" —— 那挡不住一个编得自洽的行程。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# 出门的方式。写死这几个 —— 高德那边同样的模式名（`walking` / `driving` /
# `transit` / `riding`），适配器不用再翻译一层。
MODE_WALKING = "walking"
MODE_DRIVING = "driving"
MODE_TRANSIT = "transit"
MODE_RIDING = "riding"
MODES: tuple[str, ...] = (MODE_WALKING, MODE_DRIVING, MODE_TRANSIT, MODE_RIDING)


@dataclass(frozen=True)
class GeoPoint:
    """一个地点。坐标是 GCJ-02（高德那套），**别拿它去跟别的坐标系对**。"""

    lng: float
    lat: float
    address: str = ""      # 高德回的标准地址（可能比问的详细）
    city: str = ""

    @property
    def location(self) -> str:
        """高德那套坐标写法 —— 缓存键和查路线都用它。"""
        return f"{self.lng:.6f},{self.lat:.6f}"

    def line(self) -> str:
        return f"{self.address or self.location}" + (f"（{self.city}）" if self.city else "")

    def to_detail(self) -> dict[str, object]:
        return {
            "lng": self.lng,
            "lat": self.lat,
            "address": self.address,
            "city": self.city,
        }


@dataclass(frozen=True)
class Poi:
    """一个可以去的点。名字 + 坐标是硬字段，其余拿不到就空着。"""

    poi_id: str
    name: str
    kind: str = ""            # 高德给的分类原文（"风景名胜;公园" 这种），不翻译
    city: str = ""
    address: str = ""
    point: GeoPoint | None = None
    distance_m: int | None = None   # 离这次搜索的中心多远（高德给的）
    open_time: str = ""       # 营业时间**原文**；空 = 不知道
    price: str = ""           # 门票/均价**原文**；空 = 不知道（多数时候是空的）
    rating: str = ""          # 高德给的评分原文；没有别自己算

    def line(self) -> str:
        bits = [self.name]
        if self.kind:
            bits.append(f"[{self.kind}]")
        if self.distance_m is not None:
            bits.append(f"{self.distance_m} 米")
        return " ".join(bits)

    def to_detail(self) -> dict[str, object]:
        return {
            "poi_id": self.poi_id,
            "name": self.name,
            "kind": self.kind,
            "city": self.city,
            "address": self.address,
            "location": self.point.location if self.point else "",
            "distance_m": self.distance_m,
            "open_time": self.open_time,
            "price": self.price,
            "rating": self.rating,
        }


@dataclass(frozen=True)
class Route:
    """一段路。`steps` 是给人看的那几句（走路/换乘），不是导航指令。"""

    mode: str
    distance_m: int
    duration_s: int
    from_name: str = ""
    to_name: str = ""
    steps: tuple[str, ...] = ()

    @property
    def minutes(self) -> int:
        """向上取整到分钟 —— **宁可算多一点**：校验器拿它判"这天是不是太赶"，
        把 40 分钟写成 0 会让一个排不下的行程看着刚好。"""
        return max(-(-self.duration_s // 60), 0)

    def line(self) -> str:
        how = {MODE_WALKING: "走路", MODE_DRIVING: "开车", MODE_TRANSIT: "公交/地铁",
               MODE_RIDING: "骑车"}.get(self.mode, self.mode)
        km = self.distance_m / 1000
        return f"{how} {km:.1f} 公里、约 {self.minutes} 分钟"

    def to_detail(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "distance_m": self.distance_m,
            "duration_s": self.duration_s,
            "from": self.from_name,
            "to": self.to_name,
            "steps": list(self.steps),
        }


@dataclass(frozen=True)
class Weather:
    """一天的天气。`live=True` 是实况（只有当天有），否则是预报。"""

    date: str                 # `YYYY-MM-DD`
    city: str = ""
    day_weather: str = ""
    night_weather: str = ""
    temp_low: int | None = None
    temp_high: int | None = None
    wind: str = ""
    live: bool = False

    def line(self) -> str:
        temp = (
            f"{self.temp_low}~{self.temp_high}°C"
            if self.temp_low is not None and self.temp_high is not None
            else "温度未知"
        )
        weather = self.day_weather or self.night_weather or "天气未知"
        if self.day_weather and self.night_weather and self.day_weather != self.night_weather:
            weather = f"{self.day_weather}转{self.night_weather}"
        tail = f" {self.wind}" if self.wind else ""
        return f"{self.date} {weather} {temp}{tail}".strip()

    def to_detail(self) -> dict[str, object]:
        return {
            "date": self.date,
            "city": self.city,
            "day_weather": self.day_weather,
            "night_weather": self.night_weather,
            "temp_low": self.temp_low,
            "temp_high": self.temp_high,
            "wind": self.wind,
            "live": self.live,
        }


def distance_km(left: GeoPoint, right: GeoPoint) -> float:
    """两点隔多远（公里，球面距离）。

    **地球当正球**：这一点点误差对"这两段路是不是疯了"完全够用（真地图算路是另一回事）。
    假地图和护栏都用它 —— 各写一份的话，哪天一边改了另一边就成了"两把尺子"。
    """
    radius = 6371.0
    p1, p2 = math.radians(left.lat), math.radians(right.lat)
    d_lat = p2 - p1
    d_lng = math.radians(right.lng - left.lng)
    h = math.sin(d_lat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))


# ---------------------------------------------------------------- 这一轮的真账本


# 额度那条错误长什么样（`_spend()` 里那句"…（上限 4）…"）。**按词认，不按工具名认**：
# 认错的代价只是"这条算真失败"，而真失败和额度混在一起说的代价，是让人以为高德挂了
# —— 2026-10-26 真跑一次：27 次调用里 9 次"没查成"，全都是额度挡回去的。
QUOTA_WORDS = ("上限", "额度")


@dataclass
class MapLedger:
    """这一轮**地图到底回过什么**。校验器只认这里面的数（模块头说了为什么）。

    工具每回一次就记一笔，**失败（抛 MapError）不记** —— 记了就等于把"没查到"
    当成"查到了"。周期里没有任何一笔时说"这一轮没查过地图"，而不是"地图说是空的"。
    """

    calls: dict[str, int] = field(default_factory=dict)      # 工具名 -> 调用次数
    errors: list[str] = field(default_factory=list)          # 失败的原话（回给模型的那句）
    points: dict[str, GeoPoint] = field(default_factory=dict)   # 地名/地址 -> 坐标
    pois: dict[str, Poi] = field(default_factory=dict)          # POI 名字 -> POI
    legs: dict[tuple[str, str, str], Route] = field(default_factory=dict)
    weathers: dict[str, tuple[Weather, ...]] = field(default_factory=dict)

    # ---- 记一笔 ----

    def note_call(self, tool: str) -> None:
        self.calls[tool] = self.calls.get(tool, 0) + 1

    def note_error(self, tool: str, message: str) -> None:
        """失败不记成"查到过" —— 只留一句原话，计数走 `note_call`。"""
        self.errors.append(f"{tool}：{message}")

    # ---- 两种"没查成"要分开说 ----

    @property
    def quota_refusals(self) -> tuple[str, ...]:
        """**额度用完挡回去**的那几次（工具那边如实挡的，不是地图出错）。"""
        return tuple(e for e in self.errors if any(w in e for w in QUOTA_WORDS))

    @property
    def failures(self) -> tuple[str, ...]:
        """真失败（地名认错、地图没回、参数不对）—— 这才是要去看地图的。"""
        return tuple(e for e in self.errors if not any(w in e for w in QUOTA_WORDS))

    def note_point(self, point: GeoPoint, *names: str) -> None:
        for name in (point.address, *names):
            text = (name or "").strip()
            if text:
                self.points.setdefault(text, point)

    def note_pois(self, pois: tuple[Poi, ...]) -> None:
        for poi in pois:
            if poi.name:
                self.pois.setdefault(poi.name, poi)
            if poi.point is not None:
                self.note_point(poi.point, poi.name)

    def note_route(self, route: Route, origin: GeoPoint, destination: GeoPoint) -> None:
        self.legs[(origin.location, destination.location, route.mode)] = route
        self.note_point(origin)
        self.note_point(destination)

    def note_weather(self, city: str, days: tuple[Weather, ...]) -> None:
        self.weathers[city.strip()] = days

    # ---- 查（校验器用）----

    def point(self, name: str) -> GeoPoint | None:
        """按名字找坐标：先看 geocode 过的地名，再看 POI 表。"""
        text = (name or "").strip()
        if not text:
            return None
        if text in self.points:
            return self.points[text]
        poi = self.pois.get(text)
        return poi.point if poi is not None else None

    def poi(self, name: str) -> Poi | None:
        return self.pois.get((name or "").strip())

    def leg(self, origin: str, destination: str, mode: str) -> Route | None:
        """这段路真查过吗。两个端点都得有坐标才查得到 —— 名字对不上就是没查过。"""
        from_point = self.point(origin)
        to_point = self.point(destination)
        if from_point is None or to_point is None:
            return None
        return self.legs.get((from_point.location, to_point.location, mode))

    def any_leg(self, origin: str, destination: str) -> Route | None:
        """这两点之间的**任意一种**交通方式（取最快的那条）。

        模型不写 `travel_mode` 时校验器用它（2026-11-01）：以前固定回落成
        `driving`，账本里只有 walking 的话查不到 → 这段路直接"没核对"，模型只要
        省略 mode 就能绕过通勤时间的核对。取最快的那条是对模型最宽容的比法。
        """
        from_point = self.point(origin)
        to_point = self.point(destination)
        if from_point is None or to_point is None:
            return None
        matches = [
            route for (start, end, _mode), route in self.legs.items()
            if start == from_point.location and end == to_point.location
        ]
        return min(matches, key=lambda route: route.minutes) if matches else None

    def forecast(self, city: str) -> tuple[Weather, ...]:
        return self.weathers.get((city or "").strip(), ())

    # ---- 展示 ----

    def to_detail(self) -> dict[str, object]:
        """进 `job_run.detail` 的那一份：这一轮花了多少次地图调用、拿到了什么。"""
        return {
            "calls": dict(self.calls),
            "errors": list(self.errors),
            "pois": [poi.to_detail() for poi in self.pois.values()],
            "routes": [route.to_detail() for route in self.legs.values()],
            "weather": [item.to_detail() for days in self.weathers.values() for item in days],
        }


__all__ = [
    "MODE_DRIVING",
    "MODE_RIDING",
    "MODE_TRANSIT",
    "MODE_WALKING",
    "MODES",
    "GeoPoint",
    "MapLedger",
    "distance_km",
    "Poi",
    "Route",
    "Weather",
]
