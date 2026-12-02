# src/infrastructure/adapters/llm/command_parser.py
"""入口那一档模型：**一次读全**"走哪条链 + 替谁、关于什么"。

2026-10-22 合并之前是两条路：一条判意图（另一格配置、另一个 key）、一条拆句子。
同一句话被问两遍，配置也要维护两处 —— 现在只有这一次调用，用 `[parser]` 那一格。

翻译一律**往保守方向**：

- `intent` 认不出（写了个别的词、或者没给）→ 空串，由 `CommandRouter` 当成"没读出来"；
- 说不是回复请求、或者没给出名字 → `command` 里名字就是空 —— **不猜**（认错人比
  不回答严重得多），由调用方回使用说明；
- 调用失败 / json 不合法 → `error` 记上，`intent` 空，调用方退回规则那条路。

**这里永远不抛"没听懂"**：读不出来就是个普通结果，兜底在 `CommandRouter` 那一层。
"""

from __future__ import annotations

from src.application.ports.llm_client import LlmClient, LlmError
from src.application.use_cases.command_router import INTENTS
from src.application.use_cases.reply_command import EntryReading, ReplyCommand
from src.infrastructure.adapters.llm.prompt_templates import build_parse_system


class LlmCommandParser:
    """只依赖 LlmClient 端口 —— 换哪家服务都只动 `[parser]` 那三格配置。"""

    def __init__(self, client: LlmClient) -> None:
        self._client = client

    @property
    def model(self) -> str:
        return self._client.model

    # `INTENTS` **只留一份**（路由那边那份）：这里以前自己写了个三元组，
    # 加 `memory` 时忘了同步，模型明明吐对了也被判成"认不出来"（2026-10-22 踩过）。
    def read(self, text: str) -> EntryReading:
        raw = (text or "").strip()
        if not raw:
            return EntryReading(note="空话，没调模型")
        try:
            data = self._client.complete_json(
                system=build_parse_system(),
                user=raw,
                purpose="route",
                # **这一档有硬预算（`[parser] timeout`）**：不合法也不再问第二趟
                # （一问就翻倍），慢到的回答直接丢掉 —— 用户等着看回复，不是在等它读句子。
                retry_invalid=False,
            )
        except LlmError as error:
            return EntryReading(error=str(error), note="这一档没读成")

        intent = _text(data.get("intent")).lower()
        if intent not in INTENTS:
            return EntryReading(
                data=data, note=f"模型给的 intent 认不出来：{intent or '（空）'}"
            )
        name = _text(data.get("name"))
        note = "" if name else "模型没给出名字"
        return EntryReading(
            intent=intent,
            command=ReplyCommand(raw=raw, name=name, focus=_text(data.get("focus"))),
            data=data,
            note=note,
        )


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


__all__ = ["INTENTS", "LlmCommandParser"]
