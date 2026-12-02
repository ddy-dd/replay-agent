# src/application/use_cases/travel_map_tools.py
"""给旅游模型的那四个工具 —— 地图端口的**模型能看的那一面**。

plan §6.2：只暴露 `geocode` / `search_poi` / `plan_route` / `weather` 四个。高德那边
还有距离、逆地理、IP 定位一堆接口，**适配器内部爱用就用，不进这张工具表** —— 每多
一个工具，模型就多一个选错的机会。

**`plan_route` 收的是地名，不是坐标**（跟端口不一样）：让模型先 geocode 再拿坐标
查路，它就得多走一轮，中间那串坐标抄错一个数就静默查到别处去了。地名进来、内部
认坐标，模型这边只写"西湖 → 灵隐寺"。

**回来的每条都带"地图到底给了什么"**：`open_time` / `price` 是 `null` 就是地图没给，
description 里明说了"没给就别自己填"。**不补一个像样的默认值** —— 编出来的营业时间
正好是校验器要抓的东西。

**每次调用都记进 `MapLedger`**（连失败也记）：校验器只认这本账，后台那一轮也靠它
显示"这次花了 9 次地图调用、拿到了 12 个点"。工具炸了不带走整条链 —— 把错误原样
交回模型，让它说"我没查到"，而不是自己编。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from src.application.dtos.map_result import (
    MODE_DRIVING,
    GeoPoint,
    distance_km,
    MODE_RIDING,
    MODE_TRANSIT,
    MODE_WALKING,
    MODES,
    MapLedger,
    Poi,
    Route,
    Weather,
)
from src.application.dtos.serialization import dump_json
from src.application.ports.map_provider import MapError, MapProvider

TOOL_GEOCODE = "geocode"
TOOL_SEARCH_POI = "search_poi"
TOOL_PLAN_ROUTE = "plan_route"
TOOL_WEATHER = "weather"

# 一段路的两端隔多远就算"这不对"（公里）。真跑抓过：`maps_geo` 把一家杭州的酒店
# 认到了新疆库尔勒 —— 那一段于是算成"开车 2640 分钟"，而模型差点把它写进行程。
#
# **线画在 1200**（2026-11-02 从 800 上调）：800 会把合法的跨城那一腿也拒掉
# （北京→上海 1060 公里，真跑里模型想查却拿不到数）；而认错地方的典型是
# 杭州→重庆 ~1300、杭州→库尔勒 ~3300，仍然拦得住。这是一把尺子，不是判定器 ——
# 更远的跨城（飞机/高铁）本来就不该由 `plan_route` 来算。
MAX_LEG_KM = 1200
# 一趟行程里**最多搜几次地方**（2026-10-26：真跑一趟上海搜了 11 次，光详情就 66 次）。
# 一次搜索能回满 `limit` 个点，4 次够把两天的候选铺开 —— 再多就是在换关键词重复找。
MAX_SEARCHES = 4
# 一趟里最多查几段路（两天最多 8 个点 → 7~9 段；留点余量给"换个出行方式再确认"）
MAX_ROUTES = 14
# geocode / weather 也有额度（2026-11-02）：以前只有搜索和查路上限，模型可以一直
# 认地名、一直问天气 —— 而这两个每次都是一次真请求。10 次够把一天的点认完。
MAX_GEOCODES = 10
MAX_WEATHER = 3
DEFAULT_POI_LIMIT = 10
MAX_POI_LIMIT = 20
# 天气预报就那么几天。要得再多，地图那边也回不了 —— 直接夹住并说明，
# 免得模型以为"我问了 30 天它给了 3 天"，转头把剩下 27 天自己编了。
MAX_FORECAST_DAYS = 4


class MapToolkit:
    """一次行程 run 一套。`tools()` 交给工具循环，`ledger` 交给校验器和流水。"""

    def __init__(
        self,
        provider: MapProvider,
        *,
        ledger: MapLedger | None = None,
        city_hint: str = "",
    ) -> None:
        """`city_hint`：这一趟大概在哪座城市（行程的目的地）。

        **高德认地名会认到别的省**（「灵隐寺」→ 重庆、「杭州酒家」→ 香港湾仔），
        给它一个城市提示就基本不会了。提示**只是提示**：认不出来还会不带提示再试一次，
        所以给了个"海边"这种不是城市的目的地也没关系。
        """
        self.provider = provider
        self.ledger = ledger if ledger is not None else MapLedger()
        self.city_hint = (city_hint or "").strip()
        # **这一趟的额度**（四个工具共用）：搜索和查路都有上限，见文件头的常量。
        self.budget: dict[str, int] = {}
        self._tools: list[_MapTool] = [
            GeocodeTool(provider, self.ledger, city_hint=self.city_hint,
                        budget=self.budget),
            SearchPoiTool(provider, self.ledger, city_hint=self.city_hint,
                          budget=self.budget),
            PlanRouteTool(provider, self.ledger, city_hint=self.city_hint,
                          budget=self.budget),
            WeatherTool(provider, self.ledger, city_hint=self.city_hint,
                        budget=self.budget),
        ]

    def tools(self) -> Sequence["_MapTool"]:
        return self._tools

    def by_name(self, name: str) -> "_MapTool | None":
        return next((tool for tool in self._tools if tool.name == name), None)


class _MapTool:
    """四个工具共用的那层：参数检查、错误兜底、记账、json 输出。"""

    name = ""
    spec: dict = {}

    def __init__(
        self,
        provider: MapProvider,
        ledger: MapLedger,
        *,
        city_hint: str = "",
        budget: dict[str, int] | None = None,
    ) -> None:
        self._provider = provider
        self._ledger = ledger
        self._hint = (city_hint or "").strip()
        # 这一趟用掉多少（四个工具共用一个 dict，由 `MapToolkit` 注入）
        self._budget = budget if budget is not None else {}

    def _spend(self, key: str, limit: int, message: str) -> None:
        """扣一次额度；用完了就**如实挡回去**（让模型用手上的排，而不是继续找）。

        额度是**这一趟**的（`MapToolkit` 建一份、四个工具共用）：真跑一趟上海搜了 11 次、
        光详情就 66 次 —— 而行程里一天最多用 4 个点，前几次搜索就够挑了。
        """
        used = self._budget.get(key, 0)
        if used >= limit:
            raise MapError(message)
        self._budget[key] = used + 1

    def _release(self, key: str) -> None:
        """**这次没出门**（地图报错 / 两端是同一个地方），把额度退回去。

        以前扣了就不退：一次失败不算"查到了"（`note_call` 已经不记），却把额度
        用掉了 —— 模型为了改对一个名字多试两次，整条链就被自己的额度锁死。
        """
        used = self._budget.get(key, 0)
        if used > 0:
            self._budget[key] = used - 1

    def run(self, arguments: dict[str, object]) -> str:
        try:
            payload = self._call(arguments)
        except MapError as error:
            # 地图那格的问题原样交回模型（它据此说"没查到"），**不停掉整条链**
            self._ledger.note_error(self.name, str(error))
            return dump_json({"items": [], "counts": {_MAP: 0}, "error": str(error)})
        # **只有真查成了才记一次调用**（2026-10-27）：额度挡回去的、地图失败的
        # 都不算「地图查了 N 次」—— 否则真跑 #122 的 27 次里有 9 次根本没出门，
        # 而 `map_ready`（calls>0）会在地图全挂时也当成"查过"。
        self._ledger.note_call(self.name)
        return dump_json(payload)

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        raise NotImplementedError


class GeocodeTool(_MapTool):
    name = TOOL_GEOCODE
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_GEOCODE,
            "description": (
                "把一个地名/地址换成坐标，确认这个地方确实存在（比如「杭州东站」"
                "「西湖」「三亚」）。回来的 `address` 是地图认可的标准名称 —— 后面"
                "查路线、查天气都用得着。查不到会回 `error`，那时**不要自己猜坐标**，"
                "换个更常见的写法再试，或者跟用户说查不到。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "address": {"type": "string", "description": "地名或地址，例如「杭州东站」"},
                    "city": {"type": "string", "description": "限定在哪个城市找，可空"},
                },
                "required": ["address"],
            },
        },
    }

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        address = _text(arguments, "address")
        city = _optional(arguments, "city") or self._hint
        self._spend(
            TOOL_GEOCODE, MAX_GEOCODES,
            f"这一趟已经认了 {MAX_GEOCODES} 个地名（上限 {MAX_GEOCODES}）—— "
            "用手上认过的点排，别再一个个确认了。",
        )
        try:
            try:
                point = self._provider.geocode(address, city)
            except MapError:
                if not city:
                    raise
                # 提示的城市认不出来（比如目的地写的是"海边"）—— 不带提示再试一次
                point = self._provider.geocode(address)
        except MapError:
            self._release(TOOL_GEOCODE)
            raise
        self._ledger.note_point(point, address)
        item = {
            "name": address,
            "address": point.address or address,
            "city": point.city,
            "lng": round(point.lng, 6),
            "lat": round(point.lat, 6),
        }
        return {"items": [item], "counts": {_MAP: 1}}

    def digest(self, payload: str) -> str:
        item = _first_item(payload)
        if item is None:
            return _error_text(payload)
        return f'{item.get("address")}（{item.get("city")}）→ {item.get("lng")},{item.get("lat")}'


class SearchPoiTool(_MapTool):
    name = TOOL_SEARCH_POI
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_SEARCH_POI,
            "description": (
                "在一个城市里找地方：景点、公园、博物馆、酒店、吃饭的地方都走它。"
                "`keywords` 给地名/类别（「西湖」「博物馆」「酒店」）—— **不能空**"
                "（空关键词高德会直接报参数错误），想看看这个城市有什么就给个类别词。"
                "回来每条带名字、分类、地址；**`open_time` / `price` 是 null 就是地图"
                "没给，别自己填一个**。找不到就回空数组 —— 那是「这地方没有」，不是出错。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {"type": "string", "description": "找什么，例如「博物馆」「酒店」"},
                    "city": {"type": "string", "description": "在哪个城市找"},
                    "limit": {
                        "type": "integer",
                        "description": f"最多回几条，1~{MAX_POI_LIMIT}",
                        "minimum": 1,
                        "maximum": MAX_POI_LIMIT,
                    },
                },
                "required": ["keywords", "city"],
            },
        },
    }

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        keywords = _text(arguments, "keywords")
        city = _text(arguments, "city")
        limit = _clip_int(arguments.get("limit"), default=DEFAULT_POI_LIMIT,
                          low=1, high=MAX_POI_LIMIT)
        self._spend(
            TOOL_SEARCH_POI, MAX_SEARCHES,
            f"这一趟已经搜了 {MAX_SEARCHES} 次地方（上限 {MAX_SEARCHES}）—— "
            "用手上已经有的点排，别再换关键词找了；实在不够就照实跟用户说。",
        )
        try:
            pois = self._provider.search_poi(keywords, city, limit=limit)
        except MapError:
            # 没搜成不算用掉一次（否则模型每失败一次就更接近被锁死）
            self._release(TOOL_SEARCH_POI)
            raise
        self._ledger.note_pois(pois)
        items = [_poi_item(poi) for poi in pois]
        notes = [f"在{city}找了「{keywords}」，回来 {len(items)} 个"]
        if not items:
            notes.append("一个都没有")
        # 真地图那边每个结果要再问一次详情才有坐标和营业时间，一次只补前几个 ——
        # **没补上的要说明白**，不然模型会以为"这个点没有营业时间"（其实是没问）
        partial = sum(1 for poi in pois if poi.point is None)
        if partial:
            notes.append(f"其中 {len(pois) - partial} 个查了坐标/营业时间/票价，另外 {partial} 个只有名字和地址")
        return {"items": items, "counts": {_MAP: len(items)}, "note": "；".join(notes)}

    def digest(self, payload: str) -> str:
        """一条一行：**名字 + 营业时间 + 票价 + 坐标**（坐标排路线要用，其余丢掉）。"""
        data = _payload_of(payload)
        if "error" in data:
            return f'错误：{data["error"]}'
        items = data.get("items") or []
        if not items:
            return "一个都没找到"
        lines = [
            "{name}｜{open_time}｜{price}｜{lng},{lat}".format(
                name=item.get("name") or "?",
                open_time=item.get("open_time") or "营业时间没给",
                price=item.get("price") or "票价没给",
                lng=item.get("lng"), lat=item.get("lat"),
            )
            for item in items
        ]
        note = str(data.get("note") or "")
        return f"（{note}）\n" + "\n".join(lines) if note else "\n".join(lines)


class PlanRouteTool(_MapTool):
    name = TOOL_PLAN_ROUTE
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_PLAN_ROUTE,
            "description": (
                "查两个地方之间怎么走、多远、多久。`from` / `to` 都写地名（「杭州东站」"
                "→「西湖」）。**行程里每一段通勤时间都必须来自这里** —— 不许自己估。"
                "查不到会回 `error`。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "from": {"type": "string", "description": "起点地名"},
                    "to": {"type": "string", "description": "终点地名"},
                    "mode": {
                        "type": "string",
                        "description": "出行方式",
                        "enum": list(MODES),
                    },
                },
                "required": ["from", "to"],
            },
        },
    }

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        origin_name = _text(arguments, "from")
        destination_name = _text(arguments, "to")
        mode = _optional(arguments, "mode") or MODE_DRIVING
        if mode not in MODES:
            raise MapError(f"不认识出行方式「{mode}」，只能用 {'/'.join(MODES)}")
        if origin_name == destination_name:
            # **同一个地方不用查路**（真跑里模型老这么排：两个点写成一模一样的名字，
            # 白问一次地图、回来一条"没算出"）。直接答 0，也省两次 geocode。
            return self._same_place(origin_name, mode)
        self._spend(
            TOOL_PLAN_ROUTE, MAX_ROUTES,
            f"这一趟已经查了 {MAX_ROUTES} 段路（上限 {MAX_ROUTES}）—— "
            "用手上已经有的路排，没查到的通勤时间就空着，别硬估。",
        )
        try:
            # **认过的名字直接用手上的坐标**（账本里就是这一趟认出来的）：一段路两端
            # 各 geocode 一次，一趟下来十几次 —— 而它们绝大多数刚才已经认过了。
            origin = self._ledger.point(origin_name) or self._geocode_with_hint(origin_name, self._hint)
            # 终点**先按起点的城市认**：一段路的两头几乎总在同一座城市，而高德认地名
            # 会认到**别的省的同一个名字**（真跑里「杭州酒家(延安路店)」判到了香港湾仔、
            # 「灵隐寺」判到重庆，于是那一段算出来 1300 公里）。认不出再不带城市试一次。
            destination = self._ledger.point(destination_name) or self._geocode_with_hint(
                destination_name, origin.city or self._hint
            )
            if origin.location == destination.location:
                # 名字不同、认到同一个坐标 —— 一样不用走（同样省一次查路）
                self._release(TOOL_PLAN_ROUTE)
                return self._same_place(origin_name, mode, destination_name)
            apart = distance_km(origin, destination)
            if apart > MAX_LEG_KM:
                # **宁可这一段查不成，也不能给一个荒唐的数**：那会被模型当成"地图算的"
                # 写进行程（真跑里它就写了 2640 分钟，只是自己觉得不对才没写进去）
                raise MapError(
                    f"「{origin_name}」和「{destination_name}」隔着 {apart:.0f} 公里"
                    f"（{origin.address or origin.city} → {destination.address or destination.city}）"
                    "—— 要么有一端认错了地方，要么这是一段超长途；换个更完整的名字再查"
                )
            # **端点也记一笔**：校验器要按地名找坐标来核对行程里的每一段
            self._ledger.note_point(origin, origin_name)
            self._ledger.note_point(destination, destination_name)
            route = self._provider.plan_route(origin, destination, mode)
        except MapError:
            # 认地名失败 / 查路失败 / 太远被拒 —— 都没真的查到一段路，额度退回去
            self._release(TOOL_PLAN_ROUTE)
            raise
        self._ledger.note_route(route, origin, destination)
        return {"items": [_route_item(origin_name, destination_name, route)], "counts": {_MAP: 1}}

    def _geocode_with_hint(self, name: str, hint: str) -> GeoPoint:
        try:
            return self._provider.geocode(name, hint) if hint else self._provider.geocode(name)
        except MapError:
            if not hint:
                raise
            # 提示不对（或那一端真在别的城市）—— 不带提示再来一次
            return self._provider.geocode(name)

    def _same_place(self, origin_name: str, mode: str, to_name: str = "") -> dict[str, object]:
        """两端是同一个地方：**0 公里、0 分钟**，不花一次地图调用。

        （`Route.minutes` 向上取整，0 秒就是 0 分钟 ✓；校验器拿它算"这一天忙不忙"
        也就加 0。）
        """
        route = Route(
            mode=mode, distance_m=0, duration_s=0,
            from_name=origin_name, to_name=to_name or origin_name,
            steps=("同一个地方，不用走",),
        )
        return {
            "items": [_route_item(origin_name, to_name or origin_name, route)],
            "counts": {_MAP: 1},
            "note": "两端是同一个地方",
        }

    def digest(self, payload: str) -> str:
        item = _first_item(payload)
        if item is None:
            return _error_text(payload)
        km = (item.get("distance_m") or 0) / 1000
        how = _MODE_WORDS.get(str(item.get("mode")), str(item.get("mode") or ""))
        steps = item.get("steps") or []
        tail = f"｜前几步：{'；'.join(str(step) for step in steps[:3])}" if steps else ""
        return (f'{item.get("from")} → {item.get("to")}：{km:.1f} 公里、'
                f'{how} {item.get("minutes")} 分钟{tail}')


class WeatherTool(_MapTool):
    name = TOOL_WEATHER
    spec = {
        "type": "function",
        "function": {
            "name": TOOL_WEATHER,
            "description": (
                "看一个城市最近几天的天气。**只有最近几天**（地图的预报窗口就那么长），"
                "更远的日子查不到 —— 那时别编，就写「临近再看」。有雨要提醒带伞，"
                "但别把预报写成事实。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，例如「杭州」"},
                    "days": {
                        "type": "integer",
                        "description": f"要看几天，1~{MAX_FORECAST_DAYS}",
                        "minimum": 1,
                        "maximum": MAX_FORECAST_DAYS,
                    },
                },
                "required": ["city"],
            },
        },
    }

    def _call(self, arguments: dict[str, object]) -> dict[str, object]:
        city = _text(arguments, "city")
        days = _clip_int(arguments.get("days"), default=3, low=1, high=MAX_FORECAST_DAYS)
        self._spend(
            TOOL_WEATHER, MAX_WEATHER,
            f"这一趟已经问过 {MAX_WEATHER} 次天气（上限 {MAX_WEATHER}）—— "
            "预报就那么几天，别反复问；更远的日子直接写「临近再看」。",
        )
        try:
            forecast = self._provider.weather(city, days=days)
        except MapError:
            self._release(TOOL_WEATHER)
            raise
        self._ledger.note_weather(city, forecast)
        items = [_weather_item(item) for item in forecast]
        note = f"{city}拿到 {len(items)} 天的预报"
        if not items:
            note = f"{city}这几天查不到预报（预报窗口没那么长）—— 别自己编天气"
        return {"items": items, "counts": {_MAP: len(items)}, "note": note}

    def digest(self, payload: str) -> str:
        data = _payload_of(payload)
        if "error" in data:
            return f'错误：{data["error"]}'
        items = data.get("items") or []
        if not items:
            return str(data.get("note") or "查不到预报")
        return "｜".join(
            f'{item.get("date")} {item.get("weather")} {item.get("temp_low")}~{item.get("temp_high")}°C'
            for item in items
        )


# ---------------------------------------------------------------- 小工具

_MAP = "map"
_MODE_WORDS = {
    MODE_WALKING: "走路", MODE_DRIVING: "开车", MODE_TRANSIT: "公交/地铁", MODE_RIDING: "骑车",
}


def _poi_item(poi: Poi) -> dict[str, object]:
    """一条 POI。**地图没给的字段写 null**（不是 0、不是"全天"）—— 见模块头。"""
    return {
        "name": poi.name,
        "kind": poi.kind,
        "address": poi.address,
        "city": poi.city,
        "lng": round(poi.point.lng, 6) if poi.point else None,
        "lat": round(poi.point.lat, 6) if poi.point else None,
        "distance_m": poi.distance_m,
        "open_time": poi.open_time or None,
        "price": poi.price or None,
    }


def _route_item(origin_name: str, destination_name: str, route: Route) -> dict[str, object]:
    return {
        "from": origin_name,
        "to": destination_name,
        "mode": route.mode,
        "distance_m": route.distance_m,
        "minutes": route.minutes,
        "steps": list(route.steps[:3]),
        "note": "分钟是地图算的，直接用，别改",
    }


def _weather_item(weather: Weather) -> dict[str, object]:
    return {
        "date": weather.date,
        "weather": weather.day_weather or weather.night_weather,
        "night_weather": weather.night_weather,
        "temp_low": weather.temp_low,
        "temp_high": weather.temp_high,
        "wind": weather.wind,
    }


def _payload_of(payload: str) -> dict[str, object]:
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _first_item(payload: str) -> dict[str, object] | None:
    items = _payload_of(payload).get("items")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0]
    return None


def _error_text(payload: str) -> str:
    return f'错误：{_payload_of(payload).get("error") or "什么都没拿到"}'


def _text(arguments: dict[str, object], key: str) -> str:
    value = str(arguments.get(key) or "").strip()
    if not value:
        raise MapError(f"参数「{key}」是空的，这个工具查不了")
    return value


def _optional(arguments: dict[str, object], key: str) -> str:
    return str(arguments.get(key) or "").strip()


def _clip_int(value: object, *, default: int, low: int, high: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


__all__ = [
    "DEFAULT_POI_LIMIT",
    "MAX_GEOCODES",
    "MAX_LEG_KM",
    "MAX_FORECAST_DAYS",
    "MAX_POI_LIMIT",
    "MAX_SEARCHES",
    "MAX_WEATHER",
    "TOOL_GEOCODE",
    "TOOL_PLAN_ROUTE",
    "TOOL_SEARCH_POI",
    "TOOL_WEATHER",
    "GeocodeTool",
    "MapToolkit",
    "PlanRouteTool",
    "SearchPoiTool",
    "WeatherTool",
]
