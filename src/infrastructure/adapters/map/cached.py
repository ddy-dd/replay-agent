# src/infrastructure/adapters/map/cached.py
"""给任何地图加一层「缓存 + 限流」 —— 高德适配器写出来之后直接套它就行。

    CachedMapProvider(AmapMcpProvider(...), cache=SqliteMapCache(db))

**缓存键 = 参数 + 今天**（plan §6.2 的"按工具+参数+日期"）。参数里带日期是故意的：
营业时间会改、预报一天一变，隔天的答案不该直接复用。**TTL 按小时**，管的是当天
之内 —— 天气三小时就作废一次（预报会更新），路和地点能管一整天。

**限流放在这一层**（`min_interval_s`）：所有调用都从这里出去，放这里就不用给每个
适配器各写一遍。**只有真打出去的那次才等待**，命中缓存不算 —— 否则缓存反而变慢。

**失败不缓存**（`MapError` 直接往上抛）：限流、超时、查不到都是"这一格现在坏了"，
缓存下来会把一次抖动变成一个月的错答案。

值存的是**归一化后的 json**（`dtos/map_result.py` 那几个），不是高德原始响应 ——
原始响应里带着 key 和一堆用不上的字段。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date

from src.application.dtos.map_result import GeoPoint, Poi, Route, Weather
from src.application.ports.map_cache import MapCache
from src.application.ports.map_provider import MapProvider

# 每个接口缓存多久（秒）。**键里已经有日期**，所以这里只管"当天之内多久作废一次"：
# 地点和路一整天都不会变，天气三小时就得再看一眼（预报每天更新两三次）。
TTL_SECONDS: dict[str, int] = {
    "geocode": 12 * 3600,
    "search_poi": 12 * 3600,
    "plan_route": 12 * 3600,
    "weather": 3 * 3600,
}
# 两次**真调用**之间至少隔这么久。高德的免费额度是按天给的，一秒打十个最容易撞上限。
DEFAULT_MIN_INTERVAL_S = 0.2


@dataclass
class CachedMapProvider:
    inner: MapProvider
    cache: MapCache | None = None
    min_interval_s: float = DEFAULT_MIN_INTERVAL_S
    ttl: dict[str, int] | None = None
    hits: int = 0            # 命中缓存几次（**省下来的调用**）
    misses: int = 0          # 真打出去几次

    def __post_init__(self) -> None:
        self._last_call_at = 0.0

    @property
    def name(self) -> str:
        return self.inner.name

    def stats(self) -> dict[str, int]:
        """给流水用的：这次省了几次真调用。"""
        return {"hits": self.hits, "misses": self.misses}

    # ---- 四个方法一个模子：查缓存 → 没中就真打 → 存起来 ----

    def geocode(self, address: str, city: str = "") -> GeoPoint:
        params = {"address": address, "city": city}
        hit = self._cached("geocode", params, lambda data: _load(GeoPoint, data))
        if hit is not None:
            return hit
        point = self._live(lambda: self.inner.geocode(address, city))
        self._store("geocode", params, asdict(point))
        return point

    def search_poi(
        self, keywords: str, city: str, *, types: str = "", limit: int = 10
    ) -> tuple[Poi, ...]:
        params = {"keywords": keywords, "city": city, "types": types, "limit": limit}
        hit = self._cached(
            "search_poi", params, lambda data: tuple(_load(Poi, item) for item in _list(data))
        )
        if hit is not None:
            return hit
        pois = self._live(
            lambda: self.inner.search_poi(keywords, city, types=types, limit=limit)
        )
        self._store("search_poi", params, [asdict(poi) for poi in pois])
        return pois

    def plan_route(
        self, origin: GeoPoint, destination: GeoPoint, mode: str = "driving"
    ) -> Route:
        params = {"origin": origin.location, "to": destination.location, "mode": mode}
        hit = self._cached("plan_route", params, lambda data: _load(Route, data))
        if hit is not None:
            return hit
        route = self._live(lambda: self.inner.plan_route(origin, destination, mode))
        self._store("plan_route", params, asdict(route))
        return route

    def weather(self, city: str, *, days: int = 3) -> tuple[Weather, ...]:
        params = {"city": city, "days": days}
        hit = self._cached(
            "weather", params, lambda data: tuple(_load(Weather, item) for item in _list(data))
        )
        if hit is not None:
            return hit
        forecast = self._live(lambda: self.inner.weather(city, days=days))
        self._store("weather", params, [asdict(item) for item in forecast])
        return forecast

    # ---- 内部 ----

    def _cached(self, store: str, params: dict[str, object], build: Callable[[object], object]):
        """命中就返回读好的值；**没命中、读不回来都返回 None**（当没缓存）。

        读不回来不算错：一行坏缓存不该让这一轮旅游失败，重查一次就是了。
        """
        if self.cache is None:
            return None
        raw = self.cache.get(store, _key(self.name, store, params))
        if raw is None:
            return None
        try:
            value = build(json.loads(raw))
        except (ValueError, TypeError, _BadCache):
            return None
        self.hits += 1
        return value

    def _store(self, store: str, params: dict[str, object], value: object) -> None:
        if self.cache is None:
            return
        ttl = (self.ttl or TTL_SECONDS).get(store, 3600)
        self.cache.put(
            store, _key(self.name, store, params),
            json.dumps(value, ensure_ascii=False), ttl_seconds=ttl,
        )

    def _live(self, call: Callable[[], object]) -> object:
        self._throttle()
        self.misses += 1
        return call()

    def _throttle(self) -> None:
        if self.min_interval_s <= 0:
            return
        moment = time.monotonic()
        wait = self.min_interval_s - (moment - self._last_call_at)
        if self._last_call_at and wait > 0:
            time.sleep(wait)
        self._last_call_at = time.monotonic()


def _key(provider: str, store: str, params: dict[str, object]) -> str:
    """地图 + 接口 + 参数 + 今天。**地图名必须在里面** —— 少了它，`--fake-map` 排出来的
    假数据会被真地图当成缓存命中（换适配器的那天正好是最容易被这个坑到的一天）。
    `sort_keys` 是为了同一次问法换个写法也能命中。
    """
    head = f"{provider}|{store}|"
    return head + json.dumps(params, ensure_ascii=False, sort_keys=True) + "|" + date.today().isoformat()


def _list(data: object) -> Sequence[object]:
    if not isinstance(data, list):
        raise _BadCache(f"缓存里该是数组，实际是 {type(data).__name__}")
    return data


def _load(cls, data: object):
    """把缓存里那份 json 变回 DTO。

    **字段多了少了都不炸**：只认 `cls` 现在有的字段（旧缓存里少一个新字段就用默认值，
    多出来的直接扔掉）。`Poi.point` 是唯一嵌着的那个，单独搭一下。
    """
    if not isinstance(data, dict):
        raise _BadCache(f"缓存里该是对象，实际是 {type(data).__name__}")
    known = {item.name for item in fields(cls)}
    kwargs = {key: value for key, value in data.items() if key in known}
    if cls is Poi and isinstance(kwargs.get("point"), dict):
        kwargs["point"] = _load(GeoPoint, kwargs["point"])
    try:
        return cls(**kwargs)
    except TypeError as error:      # 缺了必填字段（比如 poi_id）—— 当缓存坏了
        raise _BadCache(str(error)) from error


class _BadCache(RuntimeError):
    """缓存里那条读不回来 —— 一律当"没命中"，重查一次。"""


__all__ = ["DEFAULT_MIN_INTERVAL_S", "TTL_SECONDS", "CachedMapProvider"]
