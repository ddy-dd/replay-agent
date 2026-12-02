# src/interfaces/stacks/travel.py
"""旅游 brief 的组合根 —— 把仓储、嵌入、模型客户端、用例装到一起。

跟 `reply.py` 一样，这里是唯一允许 new 具体实现的地方。**两条链各装各的**：
旅游这一份不碰回复链的 stack / 用例 / prompt，共用的只有底层件（SQLite 连接、
嵌入接口、向量库、模型客户端）—— 那几样本来就是只读或纯工具（plan §3.1）。

**记忆检索这一格是可插拔的**（`config.embedding_ready`）：

    配了嵌入  -> SqliteVecStore + 百炼嵌入 -> 按几条写死的问法捞相关的旧事
    没配      -> 什么都不建 -> 事实那一路退回按旅游词找（一分钱不花，也不假装有相关度）

没配不是错：`--evidence-only` 本来就不需要模型，也不需要嵌入。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.application.ports.map_provider import MapProvider
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.travel_memory import TravelMemoryUseCase
from src.application.use_cases.travel_plan import TravelPlanUseCase
from src.application.use_cases.travel_preference import TravelPreferenceUseCase
from src.infrastructure.adapters.amap.mcp_provider import AmapMcpProvider
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.adapters.llm.travel_advisor import LlmTravelAdvisor
from src.infrastructure.adapters.llm.travel_planner import LlmTravelPlanner
from src.infrastructure.adapters.map.cached import CachedMapProvider
from src.infrastructure.adapters.map.fake import FakeMapProvider
from src.infrastructure.config import DEFAULT_DB_PATH, AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog
from src.infrastructure.persistence.map_cache_impl import SqliteMapCache
from src.infrastructure.persistence.message_repo_impl import SqliteMessageRepository
from src.infrastructure.persistence.profile_repo_impl import SqliteProfileRepository
from src.infrastructure.persistence.travel_session_impl import SqliteTravelSessionStore
from src.infrastructure.rag.embedding.dashscope_embedding import DashScopeEmbedding
from src.infrastructure.rag.vector_store.sqlite_vec_store import SqliteVecStore

# 旅游链不 import 回复链的**模块**（plan §3.1 那条硬线，stack 也算）。
# 共用的常量/工厂都从底层拿：`DEFAULT_DB_PATH` 走 config，`build_llm_client` 走
# infrastructure —— 不再横向借兄弟栈文件的。


@dataclass
class TravelStack:
    """装配好的一整套依赖。用完记得 close()。"""

    config: AppConfig
    messages: SqliteMessageRepository
    profiles: SqliteProfileRepository
    query: ContactQueryUseCase
    travel: TravelPreferenceUseCase
    client: OpenAiCompatibleLlmClient
    # 排行程那一套。**没有地图就是 None**（没给 `amap=` / `fake_map=`）—— CLI 据此
    # 明确报错，而不是偷偷用假地图排一份出来（假地图那份看着像真的）。
    plan: TravelPlanUseCase | None = field(default=None, repr=False)
    # 地图这一格**只露缓存**：CLI 收尾要清过期行；provider 本身在 plan 里用掉了。
    map_cache: SqliteMapCache | None = field(default=None, repr=False)
    call_log: SqliteCallLog | None = field(default=None, repr=False)
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    store: SqliteVecStore | None = field(default=None, repr=False)
    # 这一趟行程的短期记忆（槽位 + 最近几轮 + 上一版）。**None = 不记**（老测试的
    # 桩栈没有这一格，行为退回"一句话一次"）。
    sessions: SqliteTravelSessionStore | None = field(default=None, repr=False)
    memory: TravelMemoryUseCase | None = field(default=None, repr=False)
    # **只关自己建的**：传进来的仓储/账本归调用方管（2026-11-02，同 `MemoryStack`）。
    # `None` = 手工装的整份都归它（老测试直接 new 的那种）。
    _owned: tuple | None = field(default=None, repr=False)

    def _owns(self, item) -> bool:
        return item is not None and (
            self._owned is None or any(item is owned for owned in self._owned)
        )

    def close(self) -> None:
        if self._owns(self.messages):
            self.messages.close()
        if self._owns(self.profiles):
            self.profiles.close()
        if self._owns(self.call_log):
            self.call_log.close()
        if self._owns(self.run_log):
            self.run_log.close()
        if self._owns(self.store):
            self.store.close()
        if self._owns(self.map_cache):
            # 过期的地图缓存行：`get()` 会当没命中，但行只增不减。以前只有
            # `travel_cli` 那条手动路收尾时清，企微 / OpenClaw 这条从来不清 ——
            # 一年下来就是一张只涨的表（2026-11-02）。清理失败只当没清，连接照关。
            try:
                self.map_cache.purge()
            except Exception:  # noqa: BLE001 —— 关栈不能因为清缓存失败
                pass
            self.map_cache.close()
        if self._owns(self.sessions):
            # 跟 AgentStack 一样：关之前顺手清过期的（72 小时没动的那些）。
            # 不在这里清的话，再也没人聊回来的会话会一直占着一行。
            # 清理失败只当没清，**连接一定要关**。
            try:
                self.sessions.purge()
            except Exception:  # noqa: BLE001 —— 关栈不能因为清过期而失败
                pass
            self.sessions.close()

    def __enter__(self) -> "TravelStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_travel_stack(
    db_path: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    messages: SqliteMessageRepository | None = None,
    profiles: SqliteProfileRepository | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    call_log: SqliteCallLog | None = None,
    fake_map: bool = False,
    amap: bool = False,
) -> TravelStack:
    """装好一整套依赖。传了仓储/客户端就用外部的（调用方负责 close）。

    **地图这一格必须显式选一条**（两个都是 False 就没有地图，`plan` 那格是空的）：

    - `amap=True` —— 走高德（要 `[amap] key`）；没填 key 时**不静默退回假的**，
      直接把这一格留空，让入口去报那句清楚的错。
    - `fake_map=True` —— 走**离线假地图**（地名、距离、营业时间都是编的）。
      它排出来的行程看着像真的，所以得由调用方说"我知道这是假的"。

    进度出口不在这儿给：**它跟着"这一句话"走**（每个会话一个），
    所以由调用方在 `plan(progress=…)` 那一层传进来。
    """
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    message_repo = messages or SqliteMessageRepository(db)
    profile_repo = profiles or SqliteProfileRepository(db)
    ledger = call_log if call_log is not None else (None if client else SqliteCallLog(db))
    runs = SqliteJobRunLog(db)
    # 用哪一档模型：跟写回复同一个（`compose`）。理由一样 —— 它要会写中文，
    # 而"从一堆旧事里读出结论"跟写画像卡是同一类活儿。要分开也容易：换这个入参。
    llm = client or build_llm_client(
        config, config.llm.model_for("compose"), call_log=ledger
    )
    query = ContactQueryUseCase(messages=message_repo, profiles=profile_repo)

    embedding = store = None
    if config.embedding_ready:
        embedding = DashScopeEmbedding(
            api_key=config.embedding.api_key,
            base_url=config.embedding.base_url,
            model=config.embedding.model,
            dimension=config.embedding.dimension,
            timeout=config.embedding.timeout,
            batch_size=config.embedding.batch_size,
            # 旅游那五条问法各嵌一次 —— 这五次也要能看见（不然页面上只有大模型那次，
            # 而"没花钱的错觉"正是要避免的）。purpose 是公共用途，不带人名。
            call_log=ledger,
            purpose="embed:travel",
            log_payload=config.llm.log_payload,
        )
        store = SqliteVecStore(db, dimension=config.embedding.dimension)

    preference = TravelPreferenceUseCase(
        query=query,
        messages=message_repo,
        facts=profile_repo,
        advisor=LlmTravelAdvisor(llm),
        embedding=embedding,
        store=store,
    )

    # 地图这一格：**两个开关都不给（或要了高德但没配 key）就没有地图** ——
    # 那是入口去报清楚的一句话，不在这儿拿假地图顶上。
    # 真高德和假地图套同一层缓存 + 限流；缓存键里带地图名，两份互不串。
    inner: MapProvider | None = None
    if amap and config.amap_ready:
        inner = AmapMcpProvider(
            key=config.amap.key,
            base_url=config.amap.base_url,
            timeout=config.amap.timeout,
            detail_limit=config.amap.detail_limit,
            # **一个服务最多 3 个请求在飞**（高德的限制）：锁文件跟库放一个目录，
            # 这样企微进程和 CLI 同时调也超不过（见 `adapters/amap/concurrency.py`）
            lock_dir=db.parent / "locks",
            # 地图那几次调用也要能看见（跟大模型、嵌入一个口径）——
            # 一次工具调用一行，purpose 是 `map:geocode` 这种
            call_log=ledger,
            log_payload=config.llm.log_payload,
        )
    elif fake_map:
        inner = FakeMapProvider()

    map_provider = map_cache = plan_use_case = None
    if inner is not None:
        map_cache = SqliteMapCache(db)
        map_provider = CachedMapProvider(inner, cache=map_cache)
        plan_use_case = TravelPlanUseCase(
            preference=preference,
            planner=LlmTravelPlanner(llm),
            provider=map_provider,
        )

    # 这一趟行程的短期记忆（槽位 + 最近几轮 + 上一版）。跟别的仓储同一个库文件：
    # 入口两条路（`handle_travel` 直连 / `travel_agent` 工具）读写的是它，
    # 所以"接着说"才接得上 —— 不靠模型记着。
    trip_store = SqliteTravelSessionStore(db)

    return TravelStack(
        config=config,
        messages=message_repo,
        profiles=profile_repo,
        query=query,
        travel=preference,
        plan=plan_use_case,
        map_cache=map_cache,
        client=llm,
        call_log=ledger,
        run_log=runs,
        store=store,
        sessions=trip_store,
        memory=TravelMemoryUseCase(trip_store),
        _owned=tuple(
            [runs, trip_store]
            + ([message_repo] if messages is None else [])
            + ([profile_repo] if profiles is None else [])
            + ([ledger] if call_log is None and ledger is not None else [])
            + ([store] if store is not None else [])
            + ([map_cache] if map_cache is not None else [])
        ),
    )


def travel_note(db_path: str | Path | None = None, chat_id: str = "") -> str:
    """给**入口**用的一行：这个会话有没有进行中的行程（没有就是空串）。

    为什么单开这里、不塞进 `build_travel_stack`：入口每句话都要问一次，而装一整
    套旅游栈（模型客户端、嵌入、地图）太重。这里只开一个**只读**连接读一行，
    读完就关 —— 也能跟正在跑的 daily 共处。
    """
    if not chat_id:
        return ""
    try:
        with SqliteTravelSessionStore(
            Path(db_path) if db_path else DEFAULT_DB_PATH, readonly=True
        ) as store:
            return TravelMemoryUseCase(store).note(chat_id, now=datetime.now())
    except Exception:  # noqa: BLE001 —— 读不到就当"没有行程"，别把整句话卡住
        return ""


__all__ = [
    "TravelStack",
    "build_travel_stack",
]
