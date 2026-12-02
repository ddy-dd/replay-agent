# src/infrastructure/adapters/llm/factory.py
"""按 `config.toml` 造一个模型客户端 —— 全项目只此一处。

**为什么单独一个模块**：每个 `*_job` 都要跟自己 prompt 的模型说话。以前这个函数
放在 `interfaces/stacks/profile.py` 里，别的栈就得
`from …profile import build_llm_client` —— 同层兄弟之间借共用件，
改一处要回头改一圈。客户端的构造只依赖配置和适配器，本来就是这一层的事，
放到这里之后所有调用方都只往下依赖。
"""

from __future__ import annotations

from src.application.ports.llm_call_log import LlmCallLog
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.config import AppConfig


def build_llm_client(
    config: AppConfig,
    model: str,
    *,
    call_log: LlmCallLog | None = None,
) -> OpenAiCompatibleLlmClient:
    """按配置造一个模型客户端。

    `call_log` 是每次调用的流水账（后台管理要看）。**由调用方传进来、不是在这里连库**：
    这样"记到哪个库"是显式的，测试也不会莫名其妙往 data/ 里写东西。

    要不要那页草稿由 `config.llm.thinking` 说了算 —— **所有调用一个开关**，这里不按
    用途分档（理由见 `LlmConfig.thinking`）。
    """
    ###你这个写的很奇怪啊，在llm_adapter.py里直接用真实数据，在这里用config里的
    return OpenAiCompatibleLlmClient(
        api_key=config.llm.api_key,
        base_url=config.llm.base_url,
        base_response_url=config.llm.base_response_url,
        protocol=config.llm.protocol,
        model=model,
        timeout=config.llm.timeout,
        max_tokens=config.llm.max_tokens,
        temperature=config.llm.temperature,
        max_retries=config.llm.max_retries,
        call_log=call_log,
        log_payload=config.llm.log_payload,
        thinking=config.llm.thinking,
    )


__all__ = ["build_llm_client"]
