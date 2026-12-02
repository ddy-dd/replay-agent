# src/infrastructure/config.py
"""配置加载 —— 项目根目录的 config.toml + 环境变量覆盖。

**key 只放 config.toml**，它**不进版本库**（见 .gitignore），仓库里只有
`config.example.toml`。环境变量优先级更高，适合临时切换：

    REPLY_AGENT_LLM_API_KEY / _BASE_URL / _MODEL / _EXTRACT_MODEL / _COMPOSE_MODEL
    REPLY_AGENT_LLM_PROTOCOL / _RESPONSE_URL                      （接口协议 / 新协议地址）
    REPLY_AGENT_EMBED_API_KEY / _BASE_URL / _MODEL / _DIMENSION   （记忆检索用的嵌入）
    REPLY_AGENT_WECOM_BOT_ID / _SECRET / _WS_URL                  （企业微信机器人）
    REPLY_AGENT_PARSER_API_KEY / _BASE_URL / _MODEL               （拆句子用的免费模型）
    REPLY_AGENT_AMAP_KEY / _BASE_URL / _TIMEOUT / _DETAIL_LIMIT   （高德地图，旅游排行程用）
    REPLY_AGENT_AGENT_ENABLED / _MAX_TURNS                        （主 Agent；不写就是关）
    REPLY_AGENT_DB_PATH

**配置的权威在文件里，不在 dataclass 的默认值上。** 代码里的默认值只是"文件里
没写这一项时用什么"—— 把 key 写进 dataclass 默认值是**没人会读的死代码**，
而且那个文件是进版本库的。这条踩过：一度有两把 key 贴在默认值上，
`load_config()` 每次都显式赋值把它们覆盖成空串，于是"明明填了 key"而所有入口
照样退 2。

**大模型和嵌入是两笔配置**（主模型那家不一定有嵌入接口，所以嵌入常常是另一家）：
`llm` 没配 = 不能问 agent；`embedding` 没配 = 记忆照用，只是改成"全塞进 prompt"。

`[llm] thinking` 是那页草稿的开关（**默认关**，理由见 `LlmConfig.thinking`）；
开关只有这一个，不分档 —— 分档要靠代码，而"哪一档值不值"不该写死在代码里。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = PROJECT_ROOT / "config.toml"
CONFIG_EXAMPLE = PROJECT_ROOT / "config.example.toml"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "reply_agent.db"
# RAG 登记处（谁的热度到哪一档了）。原来长在 `stacks/rag.py` 里，但灌索引
# （`stacks/memory_index.py`）和每周判定两边都要读 —— 共用的路径跟 `DEFAULT_DB_PATH`
# 一起放这儿，别让两个栈互相 import。
DEFAULT_REGISTRY_PATH = PROJECT_ROOT / "data" / "rag_registry.json"


class ConfigError(RuntimeError):
    """配置文件读不了 —— **不装作没这个文件**。

    读坏了就静默退回"没有 key"，跟真的没配 key 长得一模一样，只能自己去猜；
    而 TOML 的解释器本来就会告诉你第几行写错了，那句话该原样送到人眼前。
    """

DEFAULT_BASE_URL = "https://api.deepseek.com"   # OpenAI 兼容；换本地模型改这里
DEFAULT_MODEL = "deepseek-flash"

# 嵌入（记忆检索）默认走 OpenAI 兼容端点（多数服务都是这个形状）。
# **主模型那家没有嵌入接口**，所以这一格是另一家 —— 换厂商只改 base_url + model。
#
# **这里故意不给默认地址**：不同厂商的地址不一样，写死一个（从前写的是某人的私有
# 端点字面量）会让"只填了 key"看起来配好了，第一次嵌入才 DNS 报错。三格都填才算配好。
DEFAULT_EMBED_BASE_URL = ""
DEFAULT_EMBED_MODEL = "qwen3.7-text-embedding-flash"
DEFAULT_EMBED_DIMENSION = 1024
DEFAULT_EMBED_BATCH = 10      # 现在这家单次最多 10 条，超了直接报错（换家要看它的上限）

# 高德地图 MCP（旅游链排行程用的）。**这个地址是实测能用的一条**：
# 普通 JSON-RPC over HTTP POST，回普通 JSON，不需要 session id，SSE 都不用。
DEFAULT_AMAP_BASE_URL = "https://mcp.amap.com/mcp"


@dataclass(frozen=True)
class LlmConfig:
    # **别把 key 写在这儿**：它进版本库，而且 `load_config` 根本不读默认值
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    # Responses API（新协议）的地址。留空就从 `base_url` 推（`/chat/completions`
    # 换成 `/responses`）；写了就用它 —— 有些网关两个接口不在同一个路径下。
    base_response_url: str = ""
    # **走哪套 HTTP 协议**（2026-11-12）：`chat`（默认，POST /chat/completions）
    # 或 `responses`（POST /responses，OpenAI 新协议）。**所有调用一起切**——
    # 模型客户端会按这个值选通道，业务代码一行不用动。
    # 什么时候用：哪天 provider 不再支持 /chat/completions，把这一格改成
    # "responses" 就行（base_response_url 留空会自动推地址）。
    protocol: str = "chat"
    model: str = DEFAULT_MODEL
    extract_model: str = ""    # 抽事实用的模型（留空则用 model）
    compose_model: str = ""    # 渲染画像用的模型（留空则用 model）
    timeout: int = 180
    max_tokens: int = 4096
    temperature: float = 0.2
    max_retries: int = 2
    # 要不要让模型"先打草稿再答"（那页草稿按输出 token 收费，还跟答案抢 max_tokens）。
    # **默认关**：实测抽事实那一档开着时，每次输出 1058 个 token 而关掉是 419 ——
    # 差价全在那页写完就丢的草稿上，抽事实又是整条链里量最大的一档。
    # 想开回来就把 config.toml 里这一项写成 true（所有调用一起开，没有分档）。
    thinking: bool = False
    # 每次调用的 prompt / 响应原文要不要一起留（后台管理用）。
    # 留了才答得上"模型当时到底看到了什么"；不留就只剩 token 数字。
    log_payload: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.api_key.strip())

    def model_for(self, purpose: str) -> str:
        if purpose == "extract" and self.extract_model:
            return self.extract_model
        if purpose == "compose" and self.compose_model:
            return self.compose_model
        return self.model


@dataclass(frozen=True)
class EmbeddingConfig:
    """嵌入（记忆检索那一格）。**跟大模型分开配** —— 语言模型那家通常没有嵌入接口，
    这两件事本来就是两个厂商、两个 key、两条计费。

    没配 = 不报错，退化成"把记忆全塞进 prompt"（回复链路就是这么退化的）。
    """

    # **别把 key 写在这儿**（同上）：填到 config.toml 的 `[embedding] api_key` 里
    api_key: str = ""
    base_url: str = DEFAULT_EMBED_BASE_URL
    model: str = DEFAULT_EMBED_MODEL
    # 维度决定向量表那根 `float[N]` —— **改了维度必须重建表**，所以它跟模型名一起落配置
    dimension: int = DEFAULT_EMBED_DIMENSION
    timeout: int = 60
    batch_size: int = DEFAULT_EMBED_BATCH   # 硬上限跟服务商走，见 dashscope_embedding.py

    @property
    def configured(self) -> bool:
        # 三格都要：只填 key 用不了 —— 地址和模型名没有"通用默认值"，
        # 缺了要在这里就说"没配好"，而不是等第一次嵌入才报 DNS。
        return bool(
            self.api_key.strip() and self.base_url.strip() and self.model.strip()
        )


@dataclass(frozen=True)
class WecomConfig:
    """企业微信「智能机器人」那两格 —— **不是**自建应用那套 Token/EncodingAESKey。

    走的是长连接模式，认证只认 `bot_id` + `secret`（后台：智能专区 → 智能机器人
    → 创建机器人 → API模式 → 长连接）。**别把 secret 写在这儿**，填进
    config.toml 的 `[wecom] secret`（那个文件不进版本库）。
    """

    bot_id: str = ""
    secret: str = ""
    # 留空就用 SDK 内置的 wss://openws.work.weixin.qq.com；换环境才用得上
    ws_url: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.bot_id.strip() and self.secret.strip())


@dataclass(frozen=True)
class ParserConfig:
    """**入口那一档模型**：用户在微信里发的那一句话，一次读全三件事 ——
    走哪条链（reply / travel / unknown）、替谁、重点是什么。

    跟写回复的 `[llm]` 完全分开：这活儿只要把一句话抄成结构化结果，用便宜的
    （甚至免费的）模型就够，没必要占写回复那个额度。**三格都得填才算配好**
    （base_url / model 没有默认值 —— 凭空猜一家只会猜错）。

    **2026-10-22 合并**：这一格以前只管"拆名字"，判意图是另一格（`[router.llm]`）——
    同一句话问两遍模型，还要维护两份配置。现在判链和拆句是同一次调用，**只有这一格**。

    没配不是错：退回纯死表规则（`reply_command.parse`），读不出来的句子落 `unknown`，
    机器人照样能用。
    """

    api_key: str = ""
    base_url: str = ""
    model: str = ""
    # **3 秒**：慢到的结果不要了，直接走死表兜底（见 `LlmCommandParser`）。
    # 不重试 —— 重试一次就是让用户再等一个 3 秒。
    timeout: int = 3
    # 只吐一行 json，200 足够；给大了反而让某些小模型开始"解释"
    max_tokens: int = 200
    temperature: float = 0.6

    @property
    def configured(self) -> bool:
        return bool(
            self.api_key.strip() and self.base_url.strip() and self.model.strip()
        )


@dataclass(frozen=True)
class AmapConfig:
    """高德那一格（旅游链的地图）。**只有 key 是要你填的**，别的都有默认值。

    为什么不问"用哪种传输"（plan §6.2 原来写了一个 `transport`）：实测
    `https://mcp.amap.com/mcp` 就是普通 JSON-RPC over HTTP POST，一次问答一个
    JSON 响应、**不需要 session id**，连 SSE 都不用。没有第二条真正能选的传输，
    就不摆一个只有一个值的开关（那种开关只会让人以为还有别的）。

    `detail_limit`：一次 POI 搜索回来的是**没有坐标、没有营业时间**的清单，
    要拿到那些得按 id 再问一次详情（`maps_search_detail`）。这一格是"一次搜索最多
    给几个结果补详情" —— **它直接乘在调用次数上**（每次搜索 = 1 + detail_limit 次）。

    2026-10-26 从 6 降到 **4**：真跑一趟上海搜了 11 次、光详情就 66 次；而行程里
    一天最多用 4 个点，前 4 个（按离市中心远近排）通常就够挑。要更全就调大 ——
    代价是调用次数线性涨。
    """

    key: str = ""      # **别把 key 写在这儿**，填 config.toml 的 [amap] key
    base_url: str = DEFAULT_AMAP_BASE_URL
    timeout: int = 20
    detail_limit: int = 4

    @property
    def configured(self) -> bool:
        return bool(self.key.strip())


@dataclass(frozen=True)
class AgentConfig:
    """主 Agent 那一格（2026-10-24）。**默认关** —— 开了才把"要干活"的话交给它调度。

    关了就是老样子：`CommandRouter` 按规则一次分到四条链之一；开了之后
    "旅游 / 查记录 / 说不清"都交给主 Agent，它自己挑子 Agent（`bot/agent.py`）。
    这样两个结构能并存对照，出问题一条配置切回去。
    """

    enabled: bool = False
    # 主 Agent 的轮数：它一轮只挑 1~2 个子 Agent，4 轮够"查 → 排 → 补一句"。
    max_turns: int = 4


@dataclass(frozen=True)
class AppConfig:
    db_path: Path
    llm: LlmConfig
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    wecom: WecomConfig = field(default_factory=WecomConfig)
    parser: ParserConfig = field(default_factory=ParserConfig)
    amap: AmapConfig = field(default_factory=AmapConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    source: Path | None = None   # 实际读到的配置文件（用于提示）

    @property
    def llm_ready(self) -> bool:
        return self.llm.configured

    @property
    def embedding_ready(self) -> bool:
        return self.embedding.configured

    @property
    def wecom_ready(self) -> bool:
        return self.wecom.configured

    @property
    def parser_ready(self) -> bool:
        return self.parser.configured

    @property
    def amap_ready(self) -> bool:
        return self.amap.configured

    @property
    def agent_ready(self) -> bool:
        """主 Agent 开没开。**没开就是老结构**（规则直接分到四条链）。"""
        return self.agent.enabled


def _read_file(path: Path) -> dict:
    """读 TOML。**读不了就抛，不装作没这个文件** —— 理由见 `ConfigError`。"""
    try:
        with open(path, "rb") as handle:          # tomllib 只吃二进制流
            data = tomllib.load(handle)
    except OSError as error:
        raise ConfigError(f"读不了配置文件 {path.name}：{error}") from error
    except tomllib.TOMLDecodeError as error:
        # tomllib 的报错本来就带行号，原样带出来 —— 那句话比我编的更有用
        raise ConfigError(f"{path.name} 不是合法的 TOML：{error}") from error
    return data if isinstance(data, dict) else {}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"REPLY_AGENT_{name}", default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def _number(value: object, default: float, cast):
    """配置里的数字。**只有这个键没写、或写坏了，才用默认值。**

    不能图省事写成 `raw.get(key) or default`：`0` 和 `0.0` 都是合法取值，
    而它们恰好是布尔假 —— `temperature: 0`（"别乱发挥"）会被读成 0.2，
    `max_retries: 0`（"别重试"）会被读成 2。写下的配置和实际跑的不是一回事，
    而且完全不报错，只能靠自己翻代码才发现。
    """
    if value is None:
        return cast(default)
    try:
        return cast(value)
    except (TypeError, ValueError):
        return cast(default)


def _flag(value: object, default: bool = True) -> bool:
    """配置里的开关。跟 `_number` 一个道理：**只有没写才用默认值**。

    `false` / `"false"` / `0` / `"0"` 都得读成"关" —— 直接用 bool() 会把
    字符串 `"false"` 读成真，于是"我明明关了"变成一个查不出来的笑话。
    """
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def load_config(path: str | Path | None = None) -> AppConfig:
    """读配置。**文件不存在也能跑**（只是没有 API key，会给出友好提示）；
    文件在、但读不了 —— 抛 `ConfigError`，不假装没有这个文件。"""
    config_path = Path(path).expanduser() if path else CONFIG_FILE
    raw = _read_file(config_path) if config_path.exists() else {}
    llm_raw = raw.get("llm") if isinstance(raw.get("llm"), dict) else {}

    # **协议只有两个值**：写错了直接报，不静默退回 chat —— 那种"我明明切了"的
    # 问题查起来最费劲（跟 `_number` / `_flag` 一个道理）。
    protocol = (_env("LLM_PROTOCOL") or str(llm_raw.get("protocol") or "chat")).strip().lower()
    if protocol not in ("chat", "responses"):
        raise ConfigError(
            f"[llm] protocol 只能是 \"chat\" 或 \"responses\"，现在是「{protocol}」"
        )

    llm = LlmConfig(
        api_key=_env("LLM_API_KEY") or str(llm_raw.get("api_key") or ""),
        base_url=_env("LLM_BASE_URL") or str(llm_raw.get("base_url") or DEFAULT_BASE_URL),
        base_response_url=_env("LLM_RESPONSE_URL")
        or str(llm_raw.get("base_response_url") or ""),
        protocol=protocol,
        model=_env("LLM_MODEL") or str(llm_raw.get("model") or DEFAULT_MODEL),
        extract_model=_env("EXTRACT_MODEL") or str(llm_raw.get("extract_model") or ""),
        compose_model=_env("COMPOSE_MODEL") or str(llm_raw.get("compose_model") or ""),
        timeout=_env_int("LLM_TIMEOUT", _number(llm_raw.get("timeout"), 180, int)),
        max_tokens=_env_int("LLM_MAX_TOKENS", _number(llm_raw.get("max_tokens"), 4096, int)),
        temperature=_number(llm_raw.get("temperature"), 0.2, float),
        max_retries=_number(llm_raw.get("max_retries"), 2, int),
        thinking=_flag(llm_raw.get("thinking"), False),
        log_payload=_flag(llm_raw.get("log_payload"), True),
    )

    embed_raw = raw.get("embedding") if isinstance(raw.get("embedding"), dict) else {}
    embedding = EmbeddingConfig(
        api_key=_env("EMBED_API_KEY") or str(embed_raw.get("api_key") or ""),
        base_url=_env("EMBED_BASE_URL") or str(embed_raw.get("base_url") or DEFAULT_EMBED_BASE_URL),
        model=_env("EMBED_MODEL") or str(embed_raw.get("model") or DEFAULT_EMBED_MODEL),
        dimension=_env_int("EMBED_DIMENSION", _number(embed_raw.get("dimension"),
                                                      DEFAULT_EMBED_DIMENSION, int)),
        timeout=_env_int("EMBED_TIMEOUT", _number(embed_raw.get("timeout"), 60, int)),
        batch_size=_env_int("EMBED_BATCH_SIZE", _number(embed_raw.get("batch_size"),
                                                        DEFAULT_EMBED_BATCH, int)),
    )

    wecom_raw = raw.get("wecom") if isinstance(raw.get("wecom"), dict) else {}
    wecom = WecomConfig(
        bot_id=_env("WECOM_BOT_ID") or str(wecom_raw.get("bot_id") or ""),
        secret=_env("WECOM_SECRET") or str(wecom_raw.get("secret") or ""),
        ws_url=_env("WECOM_WS_URL") or str(wecom_raw.get("ws_url") or ""),
    )

    parser_raw = raw.get("parser") if isinstance(raw.get("parser"), dict) else {}
    parser = ParserConfig(
        api_key=_env("PARSER_API_KEY") or str(parser_raw.get("api_key") or ""),
        base_url=_env("PARSER_BASE_URL") or str(parser_raw.get("base_url") or ""),
        temperature=_number(parser_raw.get("temperature"), 0.6, float),
        model=_env("PARSER_MODEL") or str(parser_raw.get("model") or ""),
        timeout=_env_int("PARSER_TIMEOUT", _number(parser_raw.get("timeout"), 3, int)),
        max_tokens=_env_int("PARSER_MAX_TOKENS",
                            _number(parser_raw.get("max_tokens"), 200, int)),
    )

    db_path = Path(_env("DB_PATH") or str(raw.get("db_path") or DEFAULT_DB_PATH)).expanduser()
    if not db_path.is_absolute():
        # 相对路径**相对配置文件所在目录**，不是当前工作目录：从别的目录跑 CLI
        # （cwd 不一样）时，以前会悄悄打开/新建另一个 data/reply_agent.db。
        db_path = (config_path.parent / db_path).resolve()

    agent_raw = raw.get("agent") if isinstance(raw.get("agent"), dict) else {}
    agent = AgentConfig(
        # 环境变量优先（跟别的开关一个口径）：临时开一次主 Agent 不用改配置文件
        enabled=_flag(_env("AGENT_ENABLED") or agent_raw.get("enabled"), False),
        max_turns=_env_int("AGENT_MAX_TURNS", _number(agent_raw.get("max_turns"), 4, int)),
    )

    amap_raw = raw.get("amap") if isinstance(raw.get("amap"), dict) else {}
    amap = AmapConfig(
        key=_env("AMAP_KEY") or str(amap_raw.get("key") or ""),
        base_url=_env("AMAP_BASE_URL") or str(amap_raw.get("base_url") or DEFAULT_AMAP_BASE_URL),
        timeout=_env_int("AMAP_TIMEOUT", _number(amap_raw.get("timeout"), 20, int)),
        detail_limit=_env_int("AMAP_DETAIL_LIMIT",
                              _number(amap_raw.get("detail_limit"), 4, int)),
    )
    return AppConfig(
        db_path=db_path,
        llm=llm,
        embedding=embedding,
        wecom=wecom,
        parser=parser,
        amap=amap,
        agent=agent,
        source=config_path if config_path.exists() else None,
    )


def missing_key_hint() -> str:
    return (
        f"没有配置 API key。任选一种：\n"
        f"  1) 复制 {CONFIG_EXAMPLE.name} 为 {CONFIG_FILE.name}，填入 llm.api_key\n"
        f"  2) 设置环境变量 REPLY_AGENT_LLM_API_KEY=xxx\n"
        f"（配置只在本机读写，别忘了它不进版本库）"
    )


def missing_wecom_hint() -> str:
    return (
        f"没有配置企业微信机器人。任选一种：\n"
        f"  1) 在 {CONFIG_FILE.name} 里填 [wecom] 的 bot_id 和 secret\n"
        f"  2) 设置环境变量 REPLY_AGENT_WECOM_BOT_ID=xxx、REPLY_AGENT_WECOM_SECRET=xxx\n"
        f"（后台位置：智能专区 → 智能机器人 → 创建机器人 → API模式 → 长连接）"
    )


def missing_amap_hint() -> str:
    return (
        f"没有配置高德 key（排行程要地图）。任选一种：\n"
        f"  1) 在 {CONFIG_FILE.name} 里填 [amap] 的 key（高德开放平台 → 应用管理 → 创建应用）\n"
        f"  2) 设置环境变量 REPLY_AGENT_AMAP_KEY=xxx\n"
        f"（不想花钱也不想配 key：`travel_cli plan --fake-map` 用离线假地图把链路跑通）"
    )
