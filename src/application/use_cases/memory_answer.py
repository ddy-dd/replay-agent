# src/application/use_cases/memory_answer.py
"""第三条专门入口：**用户点名要查某个人的记录** —— 认人，然后让 agent 自己查、自己答。

跟闲聊那条的区别只有一个：它手上绑着这个人的 `search_memory`（RAG + 关键词退化），
所以回答必须来自查到的记录。**没有"查不到就聊两句"这条退路** —— 查不到就说查不到。

跟回复链共用 `SearchMemoryTool`（那是工具实现，plan 把"工具循环的实现"列在共用
那一栏），但**用途、prompt、DTO、流水都是这一条链自己的**。
"""

from __future__ import annotations

from src.application.dtos.memory_result import MemoryAnswer
from src.application.ports.memory_advisor import MemoryAdvisor
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.reply_memory_tool import SearchMemoryTool


class MemoryAnswerUseCase:
    def __init__(
        self,
        *,
        query: ContactQueryUseCase,
        advisor: MemoryAdvisor,
        recall=None,          # MemoryRecallUseCase | None —— 没配嵌入时工具会自动退化
    ) -> None:
        self._query = query
        self._advisor = advisor
        self._recall = recall

    def ask(
        self, name: str, *, question: str = "", session_id: str | None = None
    ) -> MemoryAnswer:
        asked_for = name
        if session_id:
            # 已经知道是谁：只按 id 取一次（拿显示名），不再按名字扫。
            session = self._query.session(session_id)
            if session is not None:
                name = session.display_name
        else:
            resolution = self._query.lookup(name)
            if resolution.match is not None:
                # 会话对象就在手里，别再 `session(session_id)` 回查一遍。
                session = resolution.match.session
                session_id = session.session_id
                name = session.display_name
            else:
                # 撞车和查无此人是两回事：撞车要你选，查无此人就是没记录可查
                candidates = tuple(
                    item.session.display_name for item in resolution.candidates
                )
                if candidates:
                    return MemoryAnswer(
                        asked_for=asked_for, contact=name, question=question,
                        candidates=candidates,
                    )
                return MemoryAnswer(
                    asked_for=asked_for,
                    contact=name,
                    question=question,
                    blocked_reason=f"库里没有「{name}」这个人 —— 没有记录可查",
                )

        tool = SearchMemoryTool(
            session_id=session_id, query=self._query, recall=self._recall
        )
        draft = self._advisor.answer(question=question, tools=(tool,))
        return MemoryAnswer(
            asked_for=asked_for,
            contact=name,
            session_id=session_id,
            question=question,
            answer=draft.content,
            tool_calls=tuple(draft.tool_calls),
            rounds=draft.rounds,
            model=draft.model or self._advisor.model,
            elapsed_ms=draft.elapsed_ms,
            blocked_reason=draft.error,
            warnings=tuple(draft.warnings),
        )


__all__ = ["MemoryAnswerUseCase"]
