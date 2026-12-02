# src/infrastructure/adapters/amap/mcp_provider.py
"""高德地图 —— `MapProvider` 端口的实现，走高德的 **MCP 服务**。

**传输：MCP 的 Streamable HTTP**（`/mcp` + JSON-RPC 2.0 over POST；2026-10-23 实测）。
不用官方那个客户端 SDK —— 它就是个协议，标准库 + 仓库现成的 `ipv4_http` 就够
（开发侧的离线检查盯着"没有第三处自己偷偷 urlopen"）。实测到的三条：

1. **`Accept` 必须同时带 `application/json` 和 `text/event-stream`** —— 只给前者，
   服务端直接 406（`Client must accept both…`）。带了之后它回的是**单个 JSON**
   （不是 SSE 流），两种我们都认。
2. **它不给 `Mcp-Session-Id`**（无状态模式）—— 给了就必须每次回传，所以这边按
   "响应头里有就存下来、后面每次带上"来写，不假设有。
3. **握手（`initialize` → `notifications/initialized`）它不强制**：不握也能调。但规范
   允许服务端"没握就拒绝"，所以还是握 —— **握不上不挡路**（见 `_ensure_session`）。

工具面 15 个，这边只用到 6 个。

**只暴露 4 个方法，但内部会问 6 种工具**：

    geocode      → maps_geo
    search_poi   → maps_text_search + 每个结果一次 maps_search_detail
    plan_route   → maps_direction_{walking,driving,bicycling,transit_integrated}
                   （公交那条要两端城市，先 maps_regeocode 两次）
    weather      → maps_weather

**为什么 search_poi 要 N+1 次调用**：`maps_text_search` 回的**只有** id / 名字 / 地址 /
分类码 —— 没有坐标、没有营业时间、没有票价。而"这段路怎么走"（要坐标）、"到那儿关没关
门"（要营业时间）、"超预算没有"（要票价）全靠那三样。所以按 id 再问一次
`maps_search_detail`（那个接口给 `location` / `open_time` / `cost` / `rating`）。
一次搜索最多补 `detail_limit` 个（默认 6），**补不到的就留空，不猜**。

**key 只在发请求那一处出现**（`AmapMcpProvider._send` 里拼进 URL）：不进日志、不进报错、
不进 prompt。账本里写的 prompt/response 是 JSON-RPC 的正文 —— 那里面没有 key。

**失败一律抛 `MapError`**：HTTP 错、返回不是 json、`result.isError`（高德把"参数不对"
这类也这么回，实测空关键词会得到 `API 调用失败：INVALID_PARAMS`）都算。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src.application.dtos.map_result import (
    MODE_DRIVING,
    MODE_RIDING,
    MODE_TRANSIT,
    MODE_WALKING,
    GeoPoint,
    Poi,
    Route,
    Weather,
)
from src.application.ports.llm_call_log import CallRecord, LlmCallLog, clip
from src.application.ports.map_provider import MapError
from src.infrastructure.net import ipv4_http
from src.infrastructure.adapters.amap.concurrency import DEFAULT_SLOTS, ServiceSlots

NAME = "amap-mcp"
# 握手时告诉服务端我们按哪版协议说话（实测这家回的是 2025-03-26，会协商成它那版）
PROTOCOL_VERSION = "2025-06-18"

# 出行方式 → 高德那几个接口。公交那条要城市，单独在 `plan_route` 里处理。
_ROUTE_TOOLS = {
    MODE_WALKING: "maps_direction_walking",
    MODE_DRIVING: "maps_direction_driving",
    MODE_RIDING: "maps_direction_bicycling",
    MODE_TRANSIT: "maps_direction_transit_integrated",
}
# 一段路的步骤最多留几句（人看的，不是导航指令；整段几十句会把 prompt 撑满）
MAX_STEPS = 6
# 一次搜索最多回几条 POI（高德那边默认 20，别一次要太多）
MAX_POI = 20
# 预报窗口：实测高德给今天 + 3 天
FORECAST_DAYS = 4


@dataclass
class AmapMcpProvider:
    """高德 MCP。**key 留空就别构造它**（组合根按 `config.amap_ready` 判断）。"""

    key: str
    base_url: str = "https://mcp.amap.com/mcp"
    timeout: int = 20
    detail_limit: int = 6
    call_log: LlmCallLog | None = field(default=None, repr=False)
    log_payload: bool = True
    purpose_prefix: str = "map"
    # **一个服务最多几个请求在飞**（高德那边是 3）。`lock_dir` 给了就连跨进程一起限
    # （企微常驻进程 + CLI 同时调也超不过），不给就只管本进程。
    max_concurrency: int = DEFAULT_SLOTS
    lock_dir: str | Path | None = None

    def __post_init__(self) -> None:
        # 这一趟高德原样回了什么 —— 只为了让"归一化失败"那一行账也带着原文。
        # 不放 __init__ 参数里：它是每次调用都会盖掉的临时槽，不是配置。
        self._seen = ""
        # 传输层那几样（握手一次）：session id（这家不给）、协议版本、服务端自称
        self._handshake_done = False
        self._session = ""
        self._protocol = ""
        self._server = ""
        self._handshake_note = ""
        # 并发位：高德**单个服务并发 3**，超了那边直接拒（2026-10-26 你确认的）。
        # 每次出网都过它 —— 包括握手那两次。
        self._slots = ServiceSlots(
            slots=self.max_concurrency, lock_dir=self.lock_dir, name="amap",
        )

    @property
    def server_info(self) -> str:
        """握手时服务端自报的家门（`amap-sse-server 1.0.0 · 协议 2025-03-26`）。"""
        if not self._server and not self._protocol:
            return ""
        return f"{self._server or '高德 MCP'} · 协议 {self._protocol or '未协商'}"

    @property
    def name(self) -> str:
        return NAME

    # ------------------------------------------------------------ geocode

    def geocode(self, address: str, city: str = "") -> GeoPoint:
        text = (address or "").strip()
        if not text:
            raise MapError("地址是空的")
        arguments: dict[str, object] = {"address": text}
        if city.strip():
            arguments["city"] = city.strip()
        with self._lap("geocode", "maps_geo", arguments):
            payload = self._call("maps_geo", arguments)
            results = [row for row in (payload.get("results") or []) if isinstance(row, dict)]
            if not results:
                raise MapError(f"高德认不出「{text}」这个地方")
            # 给了城市就在那座城市里挑 —— 不给城市时高德可能认到**别的省的同一个名字**
            # （真跑里「杭州酒家(延安路店)」被认到香港湾仔）。挑不出来宁可不答。
            first = _pick_geocode(results, city)
            if first is None:
                raise MapError(
                    f"「{text}」高德认到「{_where(results[0])}」去了，不是{city.strip()}"
                    f" —— 换个更完整的名字，或者带上城市再查"
                )
            return GeoPoint(
                lng=_coord(first.get("location"))[0],
                lat=_coord(first.get("location"))[1],
                address=_administrative(first) or text,
                city=str(first.get("city") or first.get("province") or "").strip(),
            )

    # ------------------------------------------------------------ search_poi

    def search_poi(
        self, keywords: str, city: str, *, types: str = "", limit: int = 10
    ) -> tuple[Poi, ...]:
        """关键词搜。**`keywords` 不能空** —— 高德那边空关键词直接 `INVALID_PARAMS`
        （实测），所以"这个城市有什么"得由调用方给个类别词（"景点"/"酒店"/"吃饭"）。

        `types` 这一格留着但**不转成高德的分类码**：它的分类码是 6 位数字，模型给不出来；
        真要收窄就在关键词里写（"灵隐寺"比"110202"靠谱）。见 `_kind_of`。
        """
        words = (keywords or "").strip()
        if not words:
            raise MapError("搜索关键词是空的（空关键词高德会报 INVALID_PARAMS）")
        place = (city or "").strip()
        if not place:
            raise MapError("没说在哪个城市找")
        wanted = max(1, min(int(limit or 10), MAX_POI))
        arguments = {"keywords": words, "city": place, "citylimit": True}
        with self._lap("search_poi", "maps_text_search", arguments):
            payload = self._call("maps_text_search", arguments)
            rows = [row for row in (payload.get("pois") or []) if isinstance(row, dict)]
            pois: list[Poi] = []
            for index, row in enumerate(rows[:wanted]):
                poi_id = str(row.get("id") or "").strip()
                if not str(row.get("name") or "").strip():
                    continue
                pois.append(
                    self._detail(poi_id, row, place) if index < self.detail_limit
                    else _bare_poi(row, place)
                )
            return tuple(pois)

    def _detail(self, poi_id: str, row: dict, city: str) -> Poi:
        """按 id 补详情。**拿不到就当没补上**（不把"问失败"写成"这个点没营业时间"）。"""
        detail: dict = {}
        if poi_id:
            with self._lap("search_detail", "maps_search_detail", {"id": poi_id}):
                try:
                    detail = self._call("maps_search_detail", {"id": poi_id})
                except MapError:
                    detail = {}
        cost = str(detail.get("cost") or "").strip()
        name = str(detail.get("name") or row.get("name") or "").strip()
        place = str(detail.get("city") or city).strip()
        return Poi(
            poi_id=poi_id,
            name=name,
            kind=str(detail.get("type") or "").strip() or _kind_of(str(row.get("typecode") or "")),
            city=place,
            address=str(detail.get("address") or row.get("address") or "").strip(),
            # **坐标点也带上城市**：查路时（尤其公交）要用它，缺了就得再反查一次
            # —— 真跑里 11 次多余的 regeocode 就是这么来的
            point=_maybe_point(detail.get("location"), name, place),
            # `open_time` 是干净的那份（"07:30-18:00"）；`opentime2` 带"周一至周日"前缀
            open_time=str(detail.get("open_time") or detail.get("opentime2") or "").strip(),
            price=cost,
            rating=str(detail.get("rating") or "").strip(),
        )

    # ------------------------------------------------------------ plan_route

    def plan_route(
        self, origin: GeoPoint, destination: GeoPoint, mode: str = MODE_DRIVING
    ) -> Route:
        tool = _ROUTE_TOOLS.get(mode)
        if tool is None:
            raise MapError(f"不认识出行方式「{mode}」")
        arguments: dict[str, object] = {
            "origin": origin.location,
            "destination": destination.location,
        }
        if mode == MODE_TRANSIT:
            # 公交那条要城市（跨城时"必须传起点城市与终点城市"）。**城市不用反查**：
            # `geocode` 建出来的 GeoPoint 本身就带着 `city`（"杭州市"）。
            # 2026-10-26 真跑：16 段公交 → **32 次多余的反查**，就是这个 if 之前的写法
            # 造成的（一趟 133 次地图调用里它占 1/4）。只有点是从别处来的、没带城市时
            # 才反查一次。
            arguments["city"] = origin.city or self._city_of(origin)
            arguments["cityd"] = destination.city or self._city_of(destination)
        with self._lap("plan_route", tool, arguments):
            payload = self._call(tool, arguments)
            found = _route_of(payload)
            if found is None:
                raise MapError(
                    f"高德没算出「{origin.address}」到「{destination.address}」的路线"
                )
            distance_m, duration_s, steps = found
            return Route(
                mode=mode,
                distance_m=distance_m,
                duration_s=duration_s,
                from_name=origin.address or origin.location,
                to_name=destination.address or destination.location,
                steps=steps,
            )

    def _city_of(self, point: GeoPoint) -> str:
        """坐标 → 城市名（公交那条要用）。反查不出来就抛 —— 别瞎猜一个城市。

        **返回是平铺的**（实测：`{"country":"中国","province":"浙江省","city":"杭州市",
        "district":"上城区"}`），没有 `regeocode` 那层包裹 —— 一开始照文档里的样子写成了
        `payload["regeocode"]["addressComponent"]`，于是公交那条**永远**失败。
        两种都认着，换接口版本时不至于又栽一次。
        """
        arguments = {"location": point.location}
        with self._lap("regeocode", "maps_regeocode", arguments):
            payload = self._call("maps_regeocode", arguments)
            inner = payload.get("regeocode") if isinstance(payload.get("regeocode"), dict) else payload
            component = inner.get("addressComponent") if isinstance(
                inner.get("addressComponent"), dict
            ) else inner
            city = str(component.get("city") or component.get("province") or "").strip()
            if not city:
                raise MapError(f"反查不出 {point.location} 属于哪个城市（公交那条要它）")
            return city

    # ------------------------------------------------------------ weather

    def weather(self, city: str, *, days: int = 3) -> tuple[Weather, ...]:
        place = (city or "").strip()
        if not place:
            raise MapError("没说看哪个城市的天气")
        arguments = {"city": place}
        with self._lap("weather", "maps_weather", arguments):
            payload = self._call("maps_weather", arguments)
            forecasts = payload.get("forecasts")
            if not isinstance(forecasts, list):
                raise MapError(f"高德没给「{place}」的天气")
            today = date.today().isoformat()
            wanted = max(1, min(int(days or FORECAST_DAYS), FORECAST_DAYS))
            out: list[Weather] = []
            for row in forecasts[:wanted]:
                if not isinstance(row, dict):
                    continue
                day_temp = _number(row.get("daytemp"))
                night_temp = _number(row.get("nighttemp"))
                out.append(
                    Weather(
                        date=str(row.get("date") or "").strip(),
                        city=place,
                        day_weather=str(row.get("dayweather") or "").strip(),
                        night_weather=str(row.get("nightweather") or "").strip(),
                        temp_low=None if night_temp is None else int(night_temp),
                        temp_high=None if day_temp is None else int(day_temp),
                        wind=_wind(row),
                        # 高德只给预报（没有实测那半），`live` 就是"今天这条"的意思
                        live=str(row.get("date") or "") == today,
                    )
                )
            return tuple(out)

    # ------------------------------------------------------------ 一次调用

    def _call(self, tool: str, arguments: dict[str, object]) -> dict:
        """发一次 `tools/call`，回它那段 json 正文。**只发请求，不记账** ——
        账由外面那层 `_lap` 记：这一次工具调用**给成了没有**，归一化失败也算失败。

        2026-10-23 真跑之后改的：原来在这儿记 ok=1，于是"走路那条没算出路线"
        （HTTP 成了、解析失败）在后台看着像成功 —— 四段路全没拿到，账上却全是绿的。
        """
        self._ensure_session()
        data = self._rpc({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        })
        return _tool_payload(data, tool)

    def _ensure_session(self) -> None:
        """握手，**一个实例只试一次**：`initialize` → `notifications/initialized`。

        **握不上不挡路**：实测这家不握手也能调（`tools/call` 直接 200），所以失败只
        记一句、接着按无状态用。反过来"没握就拒绝"是规范允许的服务端行为 —— 所以
        这一步不能省，不然哪天它开始要求了，表现会是**每个地图调用都失败**。
        """
        if self._handshake_done:
            return
        self._handshake_done = True       # 先立flag：失败也不每轮重试
        started = time.monotonic()
        note = ""
        try:
            data = self._rpc({
                "jsonrpc": "2.0", "id": 0, "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "reply-agent", "version": "1"},
                },
            })
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            self._protocol = str(result.get("protocolVersion") or "")
            info = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
            self._server = f"{info.get('name') or ''} {info.get('version') or ''}".strip()
            # 通知：没有 id、没有回包（有的服务端回 202 空正文，`_rpc` 认这个）
            self._rpc(
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                allow_empty=True,
            )
        except MapError as error:
            note = f"握手没成，按无状态用：{error}"
            self._handshake_note = note
        self._record(
            "handshake", "initialize", {"protocol": PROTOCOL_VERSION},
            started, ok=not note, detail=note,
            response=f"{self.server_info}；session={'有' if self._session else '没有'}",
        )

    def _rpc(self, body: dict, *, allow_empty: bool = False) -> dict:
        """发一次 JSON-RPC，把信封拆开：坏 json / `error` 都变成 `MapError`。

        `allow_empty` 给"通知"那种没有回包的方法用（服务端可能回空正文）。
        """
        raw = self._post(body)
        self._seen = raw       # 归一化失败时，这句要进账（`_lap` 会取）
        data = _json_body(raw)
        if data is None:
            if allow_empty and not raw.strip():
                return {}
            raise MapError(f"高德回的读不懂：{raw[:120]}")
        if isinstance(data.get("error"), dict):
            error = data["error"]
            raise MapError(f"高德说这次不行：{error.get('message') or error}")
        return data

    def _post(self, body: dict) -> str:
        """**唯一一处出网**。key 只在这儿拼进 URL；session 有就带上、给了就存下来。

        **先拿一个并发位**：高德单个服务并发 3，超了那边直接拒。进程内和跨进程
        两把锁一起上（见 `adapters/amap/concurrency.py`）；等不到就如实报一句，
        别把请求打过去换一个 429。
        """
        try:
            with self._slots.slot():
                return self._send(body)
        except TimeoutError as error:
            raise MapError(
                f"等不到地图服务的并发位（最多 {self._slots.count} 个同时发）：{error}"
            ) from error

    def _send(self, body: dict) -> str:
        data = json.dumps(body, ensure_ascii=False).encode()
        request = urllib.request.Request(
            self.base_url + "?key=" + self.key.strip(), data=data, method="POST"
        )
        request.add_header("Content-Type", "application/json")
        # **两个都要带**（实测：只给 application/json 会 406 —— 这是规范要求的那一条）
        request.add_header("Accept", "application/json, text/event-stream")
        if self._session:
            request.add_header("Mcp-Session-Id", self._session)
        try:
            with ipv4_http.urlopen(request, timeout=self.timeout) as response:
                session = response.headers.get("Mcp-Session-Id")
                if session:
                    self._session = session
                return response.read().decode("utf-8", "replace")
        except Exception as error:  # noqa: BLE001 —— 网络这一层什么都可能抛
            raise MapError(_http_error(error)) from error

    @contextmanager
    def _lap(self, label: str, tool: str, arguments: dict[str, object]):
        """一次工具调用的账：**成没成都记一行**（成的是"高德答话并且我们读懂了"）。"""
        started = time.monotonic()
        self._seen = ""
        failed = ""
        try:
            yield
        except MapError as error:
            failed = str(error)
            raise
        except Exception as error:  # noqa: BLE001
            failed = f"{type(error).__name__}：{error}"
            raise
        finally:
            self._record(label, tool, arguments, started, ok=not failed,
                         detail=failed, response=self._seen)

    def _record(
        self,
        label: str,
        tool: str,
        arguments: dict[str, object],
        started: float,
        *,
        ok: bool,
        detail: str = "",
        response: str = "",
    ) -> None:
        """记账是旁路：写不进去只当没写，绝不带走这次查询。"""
        if self.call_log is None:
            return
        try:
            self.call_log.record(
                CallRecord(
                    purpose=f"{self.purpose_prefix}:{label}",
                    model=NAME,
                    # 地图不花 token 的钱 —— 两栏都留 0，**不是漏了**。
                    # 要看的是"问了几次、问的什么、几次没问成"，那是次数不是 token。
                    prompt_tokens=0,
                    completion_tokens=0,
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    ok=ok,
                    error=detail,
                    prompt=clip(json.dumps({"tool": tool, **arguments}, ensure_ascii=False))
                    if self.log_payload else "",
                    response=clip(response) if self.log_payload else "",
                )
            )
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 小工具


def _tool_payload(data: dict, tool: str) -> dict:
    """从（已经过了信封那层的）响应里，取那次工具调用回的那段 json。"""
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    text = "\n".join(
        str(item.get("text") or "") for item in (result.get("content") or [])
        if isinstance(item, dict)
    )
    if result.get("isError"):
        # 实测"参数不对"就是这么回的：`API 调用失败：INVALID_PARAMS`
        raise MapError(f"高德说这次查不了（{tool}）：{text.strip()[:200] or '没给原因'}")
    if not text.strip():
        raise MapError(f"高德没回内容（{tool}）")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        raise MapError(f"高德回的不是 json（{tool}）：{text[:120]}") from error
    if not isinstance(parsed, dict):
        raise MapError(f"高德回的不是一个对象（{tool}）")
    return parsed


def _json_body(raw: str) -> dict | None:
    """普通 json 还是 SSE（`data: {...}`）都认 —— 实测是前者，后者是兜底。"""
    text = (raw or "").strip()
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None
    for line in text.splitlines():
        if line.startswith("data:"):
            chunk = line[5:].strip()
            if chunk.startswith("{"):
                try:
                    value = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    return value
    return None


def _http_error(error: Exception) -> str:
    """网络这层的错，**说人话且不带 key**（URL 里那把 key 绝不能进日志）。"""
    if isinstance(error, urllib.error.HTTPError):
        detail = ""
        try:
            detail = error.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        if error.code in (401, 403):
            return f"高德的 key 不对或没权限（HTTP {error.code}）：{detail}"
        return f"高德返回 HTTP {error.code}：{detail}"
    return f"连不上高德：{type(error).__name__}：{error}"


def _coord(location: object) -> tuple[float, float]:
    """"120.212600,30.290851" → (120.2126, 30.290851)。读不出来就抛（坐标错了后面全错）。"""
    parts = str(location or "").split(",")
    if len(parts) != 2:
        raise MapError(f"高德给的坐标读不出来：{location!r}")
    try:
        return float(parts[0]), float(parts[1])
    except ValueError as error:
        raise MapError(f"高德给的坐标读不出来：{location!r}") from error


def _maybe_point(location: object, name: str, city: str = "") -> GeoPoint | None:
    if not location:
        return None
    try:
        lng, lat = _coord(location)
    except MapError:
        return None
    return GeoPoint(lng, lat, name, city)


def _bare_poi(row: dict, city: str) -> Poi:
    """没补详情的那些（超过 `detail_limit` 的）：**坐标和营业时间就是空的**，
    不是 0 也不是"全天"。下游（校验器）会看出来"这个点只有名字和地址"。
    """
    return Poi(
        poi_id=str(row.get("id") or "").strip(),
        name=str(row.get("name") or "").strip(),
        kind=_kind_of(str(row.get("typecode") or "")),
        city=city,
        address=str(row.get("address") or "").strip(),
    )


def _pick_geocode(rows: list[dict], city: str) -> dict | None:
    """在几个候选里挑出"真在这座城市"的那个。

    **给了城市就必须在那座城市里挑**：真跑里「杭州酒家(延安路店)」判到了香港湾仔 ——
    只看 `results[0]` 就会把香港的坐标当成杭州的，后面每一段路都跟着错。
    没给城市（模型没写）就只能拿第一条 —— 那是模型的问题，不是这里能猜的。
    """
    wanted = (city or "").strip().rstrip("市")
    if not wanted:
        return rows[0] if rows else None
    for row in rows:
        where = f"{row.get('province') or ''}{row.get('city') or ''}{row.get('district') or ''}"
        if wanted in where:
            return row
    return None


def _where(row: dict) -> str:
    return _administrative(row) or str(row.get("level") or "某处")


def _administrative(row: dict) -> str:
    """geo 回的只有行政区划，没有街道 —— 拼起来当地址（"浙江省杭州市上城区"）。"""
    return "".join(
        str(row.get(key) or "").strip() for key in ("province", "city", "district")
    )


def _kind_of(typecode: str) -> str:
    """高德的 6 位分类码 → 一句人话。**只区分常用的那几类**，其余留空。

    留空不是偷懒：分类码有上千个，瞎映射比不映射更坏（把"公司"标成"景点"，
    模型就会把它排进行程）。认不出来就什么都不说。
    """
    code = (typecode or "").strip()
    if not code:
        return ""
    if code.startswith("11"):
        return "风景名胜"
    if code.startswith("05"):
        return "餐饮"
    if code.startswith("10"):
        return "住宿"
    if code.startswith(("15", "16", "17", "18", "19")):
        return "交通"
    if code.startswith(("14", "06")):
        return "购物"
    return ""


def _route_of(payload: dict) -> tuple[int, int, tuple[str, ...]] | None:
    """把路线的**三种返回形状**归一成（米, 秒, 几句人话）。

    真跑抓到的三种（2026-10-23，一次一次踩出来的）：

        driving / bicycling  {"paths": [{"distance","duration","steps"}]}          ← 平的
        walking              {"route": {"paths": [...]}}                          ← 包一层
        transit              {"distance", "transits": [{"duration","segments"}]}   ← 没有 paths！

    **第三种最坑**：它明明回了数据（顶层就有 `distance`），只认 `paths` 就会判成
    "没算出" —— 那几段公交全废，还把工具轮白白烧掉（qwen 那次就是因为这个跑到上限）。
    """
    paths = payload.get("paths")
    if not isinstance(paths, list):
        wrapped = payload.get("route")
        paths = wrapped.get("paths") if isinstance(wrapped, dict) else None
    if isinstance(paths, list) and paths and isinstance(paths[0], dict):
        first = paths[0]
        return (
            int(_number(first.get("distance")) or 0),
            int(_number(first.get("duration")) or 0),
            _steps(first.get("steps")),
        )
    transits = payload.get("transits")
    if isinstance(transits, list) and transits and isinstance(transits[0], dict):
        first = transits[0]
        return (
            int(_number(payload.get("distance")) or 0),
            int(_number(first.get("duration")) or 0),
            _transit_steps(first),
        )
    return None


def _transit_steps(transit: dict) -> tuple[str, ...]:
    """公交那条没有 `steps`，只有一段一段的 `segments`：**抠出"坐哪路、从哪站到哪站"**。

    走路那段只写"步行 N 米"（它自己的 instruction 是"步行1米左转"这种导航碎句，
    摆进行程里没有信息量）。
    """
    lines: list[str] = []
    for segment in transit.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        walk = segment.get("walking")
        if isinstance(walk, dict) and _number(walk.get("distance")):
            lines.append(f"步行 {int(_number(walk.get('distance')) or 0)} 米")
        lines.extend(_bus_lines(segment.get("bus")))
    if len(lines) > MAX_STEPS:
        return tuple(lines[:MAX_STEPS]) + (f"（还有 {len(lines) - MAX_STEPS} 段）",)
    return tuple(lines)


def _bus_lines(bus: object) -> list[str]:
    if not isinstance(bus, dict):
        return []
    out: list[str] = []
    for line in bus.get("buslines") or []:
        if not isinstance(line, dict):
            continue
        name = str(line.get("name") or "").strip()
        if not name:
            continue
        start = _stop_name(line.get("departure_stop"))
        end = _stop_name(line.get("arrival_stop"))
        stops = [item for item in (line.get("via_stops") or []) if isinstance(item, dict)]
        text = f"{name}：{start}→{end}" if (start or end) else name
        if stops:
            text += f"（{len(stops)} 站）"
        out.append(text)
    return out


def _stop_name(raw: object) -> str:
    return str((raw or {}).get("name") or "").strip() if isinstance(raw, dict) else ""


def _steps(raw: object) -> tuple[str, ...]:
    """导航那几十句里只留前几句（人看的）。多了就写一句"还有 N 段"。"""
    if not isinstance(raw, list):
        return ()
    lines = [
        str(item.get("instruction") or "").strip()
        for item in raw
        if isinstance(item, dict) and str(item.get("instruction") or "").strip()
    ]
    if len(lines) > MAX_STEPS:
        return tuple(lines[:MAX_STEPS]) + (f"（还有 {len(lines) - MAX_STEPS} 段）",)
    return tuple(lines)


def _wind(row: dict) -> str:
    wind = str(row.get("daywind") or row.get("nightwind") or "").strip()
    power = str(row.get("daypower") or row.get("nightpower") or "").strip()
    if wind and power:
        return f"{wind} {power} 级"
    return wind


def _number(value: object) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


__all__ = [
    "FORECAST_DAYS",
    "MAX_POI",
    "MAX_STEPS",
    "NAME",
    "PROTOCOL_VERSION",
    "AmapMcpProvider",
]
