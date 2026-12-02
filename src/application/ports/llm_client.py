# src/application/ports/llm_client.py
"""大模型端口 —— 应用层只认这个 Protocol。

现在接云端（DeepSeek，OpenAI 兼容协议），以后换 ollama / vLLM 也是同一套接口，
业务代码一行不动，只改 config.toml 里的 base_url 和 model。

**两个方法**：要一段 json、**要一轮工具**（不挂工具时它就是一问一答的纯文本）。
`complete_text` 2026-11-12 删了：全项目零调用，纯文本那条用
`chat_with_tools(tools=[])` 就够了 —— 不留第二个只被测试摸到的入口。

2026-11-12 换回原生 function calling（`chat_with_tools`）。2026-10-23 那次删掉它、
改成"每轮一个 json"的理由是模型有工具就停不下来；2026-11-12 用同一个 prompt
在两版 qwen 上复核（13 次把「工具轮用完了」摆到它面前，0 次之后还要工具），
确认停不停由**轮次预算**决定、不由通道决定，于是换回来（见 `tool_loop.py`）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


class LlmError(RuntimeError):
    """模型调用失败：网络、限流、超时、返回不是合法 json、被截断……"""


# OpenAI 兼容协议里的消息就是普通 dict；这里不另造一层，免得每次都要翻译。
Message = dict[str, object]


@dataclass(frozen=True)
class ToolCall:
    """模型要调的一个工具（工具循环读它、执行它）。

    `arguments` 已经**解析成 dict**（各家给的是一段 json 字符串）；解析不出来时
    它是空的、`error` 里写着原因 —— 循环据此回一句"参数不是合法 json"，而不是
    把这一轮整个作废。`raw_arguments` 原样留着：下一轮要把 assistant 那条消息
    原封不动交回去，有的网关认的就是原来那串字。
    """

    call_id: str
    name: str
    arguments: dict[str, object] = field(default_factory=dict)
    raw_arguments: str = ""
    error: str = ""


@dataclass(frozen=True)
class ToolTurn:
    """一轮工具对话的结果。

    - 有 `calls` → 模型要调工具，循环执行完把它们交回去；
    - 没有 `calls`，有 `text` → **这是最终答案**（各链自己解析）；
    - 两个都没有 → 这一轮没拿到东西（适配器那边一般会重试过）。
    """

    text: str = ""
    calls: tuple[ToolCall, ...] = ()
    finish_reason: str = ""


@runtime_checkable
class LlmClient(Protocol):
    """只要能"问一句答一句"就够了（工具那一路多一个 `chat_with_tools`）。

    实现见 `infrastructure/adapters/llm/llm_adapter.py`（`OpenAiCompatibleLlmClient`；
    构造它的唯一入口是 `infrastructure/adapters/llm/factory.py`）。
    """

    @property
    def model(self) -> str:
        """当前模型名（写进事实表，便于回溯是哪版模型抽的）。"""

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int = 4096,
        temperature: float = 0.2,
        purpose: str = "",
        retry_invalid: bool = True,
    ) -> dict:
        """要一段 json 回来。返回 dict；失败抛 LlmError。"""

    def chat_with_tools(
        self,
        *,
        messages: Sequence[Message],
        tools: Sequence[dict],
        max_tokens: int = 4096,
        temperature: float = 0.2,
        purpose: str = "",
    ) -> ToolTurn:
        """要一轮工具对话：模型要么回一段话（最终答案），要么回几个工具调用。

        `messages` 就是 OpenAI 兼容的消息数组（system / user / assistant(tool_calls)
        / tool 结果 / 又一轮 user…）；`tools` 是 `spec` 那种
        `{"type": "function", "function": {name, description, parameters}}`。

        **工具循环只走这一个口**（见 `adapters/llm/tool_loop.py`）：执行、去重、
        轮次预算、摘要回填都在循环里，适配器只管"发出去、把响应读成 `ToolTurn`"。
        """


__all__ = ["LlmClient", "LlmError", "Message", "ToolCall", "ToolTurn"]
