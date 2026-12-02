# src/application/ports/chat_advisor.py
"""「能聊天、也能自己调工具的那个人」端口 —— 应用层只管要一段回答，
不管 prompt 长什么样、模型是谁、工具怎么执行。

**跟 ReplyAdvisor 分开是故意的**：那条链写的是"替某人回话"（要挑语气、要看画像），
这条只是"把问题答了"（可以瞎聊、可以查、可以调工具）。混成一个端口，两边的取向
迟早互相拖累 —— 写回复要敢开口，闲聊要敢说"我不知道"。

实现见 infrastructure/adapters/llm/chat_advisor.py。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class ChatTool(Protocol):
    """模型能主动调的一个工具 —— **按 run 构造，没有全局注册表**。

    跟回复链那个 `ReplyTool` 同形，但**各写一份**：那条链的工具只查"这个人"，
    这条将来要挂 MCP（地图、天气、搜索…），边界不一样。

    **实现：目前没有生产实现** —— `ChatReplyUseCase` 传的就是空工具表；
    以后挂 MCP（地图、天气、搜索）时在 `infrastructure/adapters` 下实现它。
    """

    @property
    def spec(self) -> dict:
        """OpenAI 工具声明的 `{"type": "function", "function": {...}}`。"""

    def run(self, arguments: dict[str, object]) -> str:
        """执行一次，返回能塞进 `role=tool` 的 json 字符串。"""


@dataclass(frozen=True)
class ChatDraft:
    """模型交回来的一段话（以及它在过程中调了什么）。"""

    content: str = ""
    tool_calls: tuple = ()          # ChatToolTrace
    rounds: int = 0
    model: str = ""
    elapsed_ms: int = 0
    error: str = ""                 # 非空 = 这一轮没答成（超时 / 返回不合法）
    warnings: tuple[str, ...] = field(default=())


@runtime_checkable
class ChatAdvisor(Protocol):
    """把一句话答了。

    实现见 `infrastructure/adapters/llm/chat_advisor.py`（`LlmChatAdvisor`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（展示、回溯用）。"""

    def answer(
        self, question: str, *, tools: Sequence[ChatTool] = ()
    ) -> ChatDraft:
        """答一段话。**答不出来就说答不出来**，别硬凑 —— 这段会原样发给用户。

        `tools` 是这一轮允许它自己调的工具。**空表是正常的**（这一版还没有工具）：
        循环照样跑，只是不会有工具轮。
        """
