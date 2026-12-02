# src/application/use_cases/chat_reply.py
"""第三条链：**把用户问的那句话答了**（闲聊 / 问答 / 让它查点什么）。

路由判成 `unknown` 的句子走这里 —— 既不是"替谁写话"，也不是"排行程"，那就是
一个普通问题。答得上来就答，需要外部信息时让 agent 自己调工具（function call / MCP）。

**这一条链没有"发送对象"**：不替任何人发消息，也不读谁的画像。它只有一句话进、
一段话出 —— 所以它比另外两条都薄。**薄是故意的**：句子越少，它跟那两条链串台的
机会就越少（plan §3.1 的硬线是三条链互不共用状态和提示词）。

**工具按 run 传进来**，没有全局注册表：这一版是空表（MCP 还没接、记忆检索要指定
人名），循环那边照样就位 —— 挂上工具的那天，这个文件一行不用改。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.chat_result import ChatReply
from src.application.ports.chat_advisor import ChatAdvisor, ChatTool


class ChatReplyUseCase:
    def __init__(
        self,
        *,
        advisor: ChatAdvisor,
        tools: Sequence[ChatTool] = (),
    ) -> None:
        self._advisor = advisor
        self._tools = tuple(tools)

    def answer(self, question: str, *, channel: str = "") -> ChatReply:
        """答一句。**答不出来是正常结果**（模型超时、返回空），照实记进
        `blocked_reason`，不抛给入口 —— 闲聊这条路上没有"必须给出答案"这回事。
        """
        question = (question or "").strip()
        if not question:
            return ChatReply(blocked_reason="空话，没什么可答的", channel=channel)

        draft = self._advisor.answer(question, tools=self._tools)
        return ChatReply(
            question=question,
            answer=draft.content,
            channel=channel,
            model=draft.model or self._advisor.model,
            elapsed_ms=draft.elapsed_ms,
            rounds=draft.rounds,
            tool_calls=tuple(draft.tool_calls),
            blocked_reason=draft.error,
            warnings=tuple(draft.warnings),
        )


__all__ = ["ChatReplyUseCase"]
