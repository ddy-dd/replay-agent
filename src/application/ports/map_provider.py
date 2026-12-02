# src/application/ports/map_provider.py
"""地图端口 —— 应用层只认这四个方法。

**只向模型暴露四件事**（plan §6.2）：认地点、找 POI、查一段路、看天气。
高德那边还有 regeocode / ip_location / distance / detail 等一堆接口，**适配器内部
爱用就用，不进这个端口** —— 每多一个工具，模型就多一个选错的机会，而旅游这件事
用不上它们。

**失败一律抛 `MapError`，不许回一个空的当答案**：查无此地、没配 key、限流、超时
都是"这一格坏了"，不是"这个地方不存在"。工具那层会把它原样交给模型（`{error: …}`），
模型据此说"我没查到"，而不是编一个出来。

**这一格不认识"行程"**：它只回答"从 A 到 B 多远多久"，"一天排不排得下"是校验器的活
（`domain/services/travel_validation.py`）—— 分开才能把地图换成假的、把行程逻辑照测。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.application.dtos.map_result import GeoPoint, Poi, Route, Weather


class MapError(RuntimeError):
    """地图这一格坏了：查不到、没 key、限流、超时、返回读不懂……"""


@runtime_checkable
class MapProvider(Protocol):
    """地图能力（地理编码、搜地点、算路线）。

    实现见：
    - `infrastructure/adapters/amap/mcp_provider.py`（`AmapMcpProvider`，高德 MCP，生产）
    - `infrastructure/adapters/map/cached.py`（`CachedMapProvider`，缓存 + 并发限流外壳）
    - `infrastructure/adapters/map/fake.py`（`FakeMapProvider`，离线自测，地名/距离都是假的）
    """

    @property
    def name(self) -> str:
        """这一格是谁（`amap-mcp` / `amap-web` / `fake`）—— 写进流水，便于回溯。"""

    def geocode(self, address: str, city: str = "") -> GeoPoint:
        """地名/地址 → 坐标。**查不到抛 MapError**，不要猜一个像的。"""

    def search_poi(
        self, keywords: str, city: str, *, types: str = "", limit: int = 10
    ) -> tuple[Poi, ...]:
        """按关键词找地方。`keywords` **不能空**（高德那边空关键词直接报参数错，
        实测过）—— "看看这个城市有什么"得让调用方给个类别词。`types` 是留着的一格，
        现在没人用（高德的分类码是 6 位数字，模型给不出来）。

        **回空不算错**（那儿真没有），但**拿不到营业时间/票价就留空** ——
        见 `Poi` 那头写的：空着是"不知道"，填一个像样的数是编。
        """

    def plan_route(
        self, origin: GeoPoint, destination: GeoPoint, mode: str = "driving"
    ) -> Route:
        """一段路。`mode` 见 `map_result.MODES`。

        拿不到就抛 —— **不要拿直线距离除以车速编一个时长**：那正是模型最爱干的
        事，而这边编的数会被当成地图说的，一路带到校验器和用户面前。
        """

    def weather(self, city: str, *, days: int = 3) -> tuple[Weather, ...]:
        """今明后几天的天气。**高德的预报只有最近几天**：排到下个月的行程，

        这一格回不了就是回不了（返回空），别拿"常年平均"凑 —— 校验器会把远期
        一律标成「临近再看」。
        """


__all__ = ["MapError", "MapProvider"]
