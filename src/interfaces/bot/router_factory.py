# src/interfaces/bot/router_factory.py
"""按配置装一个路由。**默认纯规则，不需要任何 key。**

规则读全了就到此为止（显式回复前缀 + 拆得出名字 / 旅游词 / 活跃会话槽位）；
**读不全时用 `[parser]` 那一档模型读一次** —— 一次同时拿到"走哪条链"和"替谁、关于什么"。

**为什么就是 `[parser]` 那一格、不另开一格**（2026-10-22 合并，用户定的）：
判链和拆句问的是同一句话，分两处就是同一句话问两遍模型，还要多维护一份配置和
另一个 key。现在入口只调一次，配置也只有一处。

没配 `[parser]` 就退回纯规则：读不出来的句子落 `unknown`，照样能用。

**主 Agent 开着时强制纯规则**（2026-11-13）：旅游 / 查记录 / 说不清这三类都由它
调度，入口判成哪一种它都不看 —— `Dispatcher.handle` 只把 REPLY 直连回复链
（2 秒预算那条），其余全交给主 Agent。再按 `[parser]` 调一次模型，只换来一个
没人消费的结果，还白等一次超时。显式回复前缀照样由死规则认，命令也由规则拆；
只有「前缀在、名字没拆出来」这种情况会少一次模型补读，而那一句话里本来就没有
名字，模型也补不出来。
"""

from __future__ import annotations

from src.application.use_cases.command_router import CommandRouter
from src.infrastructure.adapters.llm.command_parser import LlmCommandParser
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.config import AppConfig
from src.infrastructure.persistence.call_log_impl import SqliteCallLog


def build_command_router(config: AppConfig) -> CommandRouter:
    # **主 Agent 开着：不装入口模型**。非回复句（travel / memory / unknown）全归
    # 主 Agent 调度，`Dispatcher` 只看 REPLY；判成哪一种都没人消费，再调 `[parser]`
    # 纯属白花 —— 而且每句话都要白建一个 HTTP 客户端 + 一条 SQLite 连接。
    # 「显式回复前缀」不受影响：那是纯规则，回复链照样直连。
    if config.agent_ready:
        return CommandRouter()
    if not config.parser_ready:
        return CommandRouter()

    entry = config.parser
    client = OpenAiCompatibleLlmClient(
        api_key=entry.api_key,
        base_url=entry.base_url,
        model=entry.model,
        # 入口在热路径上：这一档的超时是**硬预算**（配置写几秒就是几秒）
        timeout=max(1, int(round(entry.timeout))),
        max_retries=0,                  # 超时就当"没读出来"，不再让用户多等一轮
        max_tokens=entry.max_tokens,    # 只吐一行 json
        temperature=entry.temperature,
        # 关掉草稿：有些模型默认先想一大段，几百 token 会被它吃光，
        # json 还没开始写就被截断了
        send_thinking=True,
        log_payload=config.llm.log_payload,
        # **入口这一档的调用也要进流水**：它也是花钱的，而且"这句话被判成了什么、
        # 模型原样吐了什么"是最常要回头查的两样（以前它没有账本，后台看不到）。
        call_log=SqliteCallLog(config.db_path),
    )
    return CommandRouter(entry=LlmCommandParser(client))


__all__ = ["build_command_router"]
