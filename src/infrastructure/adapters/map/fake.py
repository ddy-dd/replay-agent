# src/infrastructure/adapters/map/fake.py
"""一个**离线的小地图** —— 给冒烟测试和没配 key 时的 dry-run 用。

它不是一个"照稿念"的桩：里面有一份小小的世界（十个城市、每城几个 POI、坐标写死），
距离按球面距离乘 1.3（路不是直线）算，速度按出行方式给。所以校验器那条线上
**时长和距离是真的算出来的**，不是编的 —— 换个 POI 顺序，通勤时间就跟着变，
"一天排太满"能被真触发。

**它不知道的事就说不知道**：没有实时房价、没有营业时间的地方就留空（跟高德一样），
不认识的城市抛 `MapError`（跟真接口查无此地一个口径）。别为了让演示好看给它补数据 ——
那会把"校验器能抓到问题"这件事一起演没了。

**天气是照日期编的**（同一个城市同一天永远同一个结果，便于对比两次跑的差异），
只覆盖最近三天，跟高德的预报窗口一致。假数据只为把链路跑通，**别拿它对答案**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from src.application.dtos.map_result import (
    MODE_DRIVING,
    distance_km,
    MODE_RIDING,
    MODE_TRANSIT,
    MODE_WALKING,
    GeoPoint,
    Poi,
    Route,
    Weather,
)
from src.application.ports.map_provider import MapError

NAME = "fake"
# 预报窗口 —— **跟高德对齐**（实测今天 + 3 天）。两边的窗口不一样的话，
# "临近再看"那条校验在假地图上验出来的结论，换真地图就不成立了。
FORECAST_DAYS = 4

# 城市中心（GCJ-02 量级就够了，这里只是为了让距离像回事）
_CITIES: dict[str, tuple[float, float]] = {
    "杭州": (120.155, 30.274),
    "南京": (118.796, 32.060),
    "芜湖": (118.376, 31.326),
    "马鞍山": (118.508, 31.670),
    "上海": (121.473, 31.230),
    "厦门": (118.089, 24.479),
    "三亚": (109.508, 18.247),
    "成都": (104.066, 30.572),
    "青岛": (120.383, 36.067),
    "北京": (116.407, 39.904),
}

# 每个城市几个点：(名字, 分类, 营业时间, 票价, 离城市中心的经纬偏移)
#
# 刻意留了几处"高德也给不出来"的空：酒店没有房价、公园没有票价 —— 校验器那句
# 「有价格才核预算，没有就标 unknown」得靠它们才验得到。
_POIS: dict[str, tuple[tuple[str, str, str, str, float, float], ...]] = {
    "杭州": (
        ("西湖", "风景名胜;公园", "全天", "", 0.010, 0.008),
        ("灵隐寺", "风景名胜;寺庙", "07:00-18:00", "45 元", -0.020, 0.012),
        ("河坊街", "购物;特色街区", "09:00-22:00", "", 0.006, -0.004),
        ("宋城", "风景名胜;主题公园", "10:00-21:00", "320 元", -0.090, -0.045),
        ("西溪湿地", "风景名胜;公园", "07:30-17:30", "80 元", -0.055, 0.020),
        ("西湖边的酒店", "住宿;酒店", "", "", 0.012, 0.010),
    ),
    "南京": (
        ("中山陵", "风景名胜;陵园", "08:30-17:00", "免费", 0.045, 0.014),
        ("夫子庙", "风景名胜;寺庙", "全天", "", -0.010, -0.012),
        ("南京博物院", "文化;博物馆", "09:00-17:00", "免费", 0.030, 0.006),
    ),
    "厦门": (
        ("鼓浪屿", "风景名胜;岛屿", "全天", "35 元", -0.020, -0.018),
        ("曾厝垵", "购物;特色街区", "全天", "", 0.004, -0.030),
        ("环岛路", "风景名胜;海滨", "全天", "", 0.020, -0.020),
    ),
    "芜湖": (
        ("方特欢乐世界", "风景名胜;主题公园", "09:30-17:30", "230 元", 0.060, 0.030),
        ("镜湖", "风景名胜;公园", "全天", "", 0.003, 0.002),
    ),
    "马鞍山": (
        ("采石矶", "风景名胜;公园", "08:00-17:00", "60 元", -0.020, 0.010),
    ),
    "上海": (
        ("外滩", "风景名胜;景点", "全天", "", 0.004, 0.002),
        ("迪士尼", "风景名胜;主题公园", "08:30-20:30", "475 元", -0.180, -0.230),
        ("豫园", "风景名胜;园林", "09:00-16:30", "40 元", -0.002, -0.003),
    ),
    "三亚": (
        ("亚龙湾", "风景名胜;海滨", "全天", "", 0.140, -0.060),
        ("天涯海角", "风景名胜;景点", "07:30-18:00", "68 元", -0.190, -0.010),
        ("蜈支洲岛", "风景名胜;岛屿", "08:00-17:30", "168 元", 0.180, 0.130),
    ),
    "成都": (
        ("宽窄巷子", "购物;特色街区", "全天", "", 0.010, 0.008),
        ("大熊猫繁育研究基地", "风景名胜;动物园", "07:30-18:00", "55 元", 0.080, 0.050),
    ),
    "青岛": (
        ("栈桥", "风景名胜;景点", "全天", "", -0.010, -0.008),
        ("崂山", "风景名胜;山", "07:00-17:00", "95 元", 0.180, 0.100),
    ),
    "北京": (
        ("天安门", "风景名胜;景点", "05:00-22:00", "", -0.010, -0.008),
        ("故宫博物院", "文化;博物馆", "08:30-17:00", "60 元", -0.008, -0.006),
        ("八达岭长城", "风景名胜;古迹", "06:30-16:30", "40 元", -0.400, 0.360),
    ),
}

# 各出行方式的平均速度（公里/小时）。走路慢、开车看路况 —— 编得保守一点，
# 免得假地图把"一天五个点"算得刚好排得下（真高德算下来多半排不下）。
_SPEED_KMH = {
    MODE_WALKING: 4.0,
    MODE_DRIVING: 25.0,
    MODE_TRANSIT: 18.0,
    MODE_RIDING: 12.0,
}


@dataclass
class FakeMapProvider:
    """没配 key 时的那张地图。`calls` 记着每个工具被叫过几次（缓存测试要用）。"""

    fail: tuple[str, ...] = ()      # 让某个工具直接抛错（试"地图挂了"那条路）
    cities: dict[str, tuple[float, float]] = field(default_factory=dict)
    pois: dict[str, tuple[tuple[str, str, str, str, float, float], ...]] = field(
        default_factory=dict
    )
    calls: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.cities:
            self.cities = dict(_CITIES)
        if not self.pois:
            self.pois = dict(_POIS)

    @property
    def name(self) -> str:
        return NAME

    # ---- geocode ----

    def geocode(self, address: str, city: str = "") -> GeoPoint:
        self._count("geocode")
        text = (address or "").strip()
        if not text:
            raise MapError("地址是空的")
        found = self._point_of(text, city)
        if found is None:
            raise MapError(f"认不出「{text}」这个地方（离线小地图里只有十个城市）")
        # **给了城市就必须在那座城市**（跟真高德一个口径：它会认到别的省的同名地方，
        # 所以真适配器也是"不在这个城市就报错"）。提示不对时调用方会不带提示再来一次。
        hint = (city or "").strip()
        known = self._city_of(hint) if hint else None
        if hint and (known is None or found.city != known):
            raise MapError(f"「{text}」不在「{hint}」（离线小地图里认的是 {found.city or '别处'}）")
        return found

    # ---- search_poi ----

    def search_poi(
        self, keywords: str, city: str, *, types: str = "", limit: int = 10
    ) -> tuple[Poi, ...]:
        self._count("search_poi")
        words = [word for word in (keywords or "").split() if word]
        if not words:
            # 跟真高德一个口径：空关键词它直接报 `INVALID_PARAMS`（实测过）
            raise MapError("搜索关键词是空的（空关键词高德会报 INVALID_PARAMS）")
        target = self._city_of(city or keywords)
        if target is None:
            raise MapError(f"离线小地图里没有「{city or keywords}」这地方")
        center = self._center(target)
        rows = self.pois.get(target, ())
        found: list[Poi] = []
        for name, kind, open_time, price, d_lng, d_lat in rows:
            if not any(word in name or word in kind for word in words):
                continue
            point = GeoPoint(center.lng + d_lng, center.lat + d_lat, name, target)
            found.append(
                Poi(
                    poi_id=f"fake:{target}:{name}",
                    name=name,
                    kind=kind,
                    city=target,
                    address=f"{target}市{name}",
                    point=point,
                    distance_m=int(distance_km(center, point) * 1000),
                    open_time=open_time,
                    price=price,
                )
            )
        found.sort(key=lambda poi: poi.distance_m or 0)
        return tuple(found[:limit])

    # ---- plan_route ----

    def plan_route(
        self, origin: GeoPoint, destination: GeoPoint, mode: str = MODE_DRIVING
    ) -> Route:
        self._count("plan_route")
        if mode not in _SPEED_KMH:
            raise MapError(f"不认识出行方式「{mode}」")
        straight = distance_km(origin, destination) * 1000
        # 路不是直线：乘 1.3 当绕路。**这 1.3 是编的**，只有真地图才作数 ——
        # 它的用处是别让假数据算得比现实还短。
        distance_m = int(straight * 1.3)
        hours = distance_m / 1000 / _SPEED_KMH[mode]
        return Route(
            mode=mode,
            distance_m=distance_m,
            duration_s=int(hours * 3600),
            from_name=origin.address or origin.location,
            to_name=destination.address or destination.location,
            steps=(f"{origin.address or origin.location} → {destination.address or destination.location}",),
        )

    # ---- weather ----

    def weather(self, city: str, *, days: int = 3) -> tuple[Weather, ...]:
        self._count("weather")
        target = self._city_of(city)
        if target is None:
            raise MapError(f"离线小地图里没有「{city}」这地方")
        today = date.today()
        # **只给四天**，跟高德的窗口一样（实测高德给今天 + 3 天）：排到半个月后的行程，
        # 这一格就是空的，校验器会把那几天标成「临近再看」。
        wanted = max(min(days, FORECAST_DAYS), 1)
        return tuple(
            _fake_weather(target, today + timedelta(days=offset))
            for offset in range(wanted)
        )

    # ---- 内部 ----

    def _count(self, tool: str) -> None:
        self.calls.append(tool)
        if tool in self.fail:
            raise MapError(f"（离线小地图：这次让它坏给你看）{tool}")

    def _city_of(self, text: str) -> str | None:
        for name in self.cities:
            if name and name in text:
                return name
        return None

    def _center(self, city: str) -> GeoPoint:
        lng, lat = self.cities[city]
        return GeoPoint(lng, lat, f"{city}市中心", city)

    def _point_of(self, name: str, city: str) -> GeoPoint | None:
        """认一个地名。**先看名字里有没有城市**（「杭州东站」就归杭州），再满地图找同名
        的 —— 跟真接口一个脾气：只有一个同名的地方才给答案，撞名要你说清楚是哪个。"""
        wanted = self._city_of(city) or self._city_of(name)
        if wanted:
            return self._in_city(wanted, name)
        if name in self.cities:
            return self._center(name)
        found = [(one, point) for one in self.cities if (point := self._in_city(one, name))]
        if len(found) == 1:
            return found[0][1]
        if len(found) > 1:
            raise MapError(f"「{name}」在好几个城市都有，写上城市名再查")
        return None

    def _in_city(self, city: str, name: str) -> GeoPoint | None:
        if not name or name == city:
            return self._center(city)
        center = self._center(city)
        for poi_name, _kind, _open, _price, d_lng, d_lat in self.pois.get(city, ()):
            if poi_name == name:
                return GeoPoint(center.lng + d_lng, center.lat + d_lat, poi_name, city)
        # 车站 / 机场：真地图查得到，假地图不逐个编号 —— 认关键字就行。
        # **这属于"假地图的宽容"，不是编数据**：地址就用你问的那个名字。
        if any(word in name for word in ("站", "机场", "客运")):
            return GeoPoint(center.lng + 0.040, center.lat + 0.020, name, city)
        return None


def _fake_weather(city: str, when: date) -> Weather:
    """照城市和日期编一天的天气 —— 同一个城市同一天永远同一个结果。"""
    weathers = ("晴", "多云", "阴", "小雨", "中雨")
    seed = sum(ord(ch) for ch in city) + when.toordinal()
    day_weather = weathers[seed % len(weathers)]
    base = 16 + (seed % 9)
    return Weather(
        date=when.isoformat(),
        city=city,
        day_weather=day_weather,
        night_weather="多云" if day_weather in {"晴", "多云"} else day_weather,
        temp_low=base - 4,
        temp_high=base + 4,
        wind="东南风 3 级",
        live=when == date.today(),
    )


__all__ = ["FORECAST_DAYS", "NAME", "FakeMapProvider"]
