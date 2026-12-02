# src/application/use_cases/travel_memory.py
"""一次行程的短期记忆 —— 读出来、补一句、记下这一版。

**它只做三件事**（plan §6.5 第三层）：

1. `recall`：这个会话有没有一趟还在进行的行程（72 小时空闲作废）；
2. `observe`：把你这一句话里的槽位并进去、原文记一轮；说了「重新规划」或换了目的地
   就另起一趟；
3. `remember`：排完之后把这一版行程（`plan_text`）记下来，下一轮改它、不从零排。

**摘要器还没做**（有意）：只留最近 `MAX_TURNS` 轮原文，更早的丢掉并**在 warnings
里说一声** —— 至少查得到"它为什么忘了"。等真出现聊到第 7 轮的行程再上摘要。
真到那时候，摘要**也只能压对话，不许碰槽位**（否则一次压缩能把「三天」写成「五天」）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from src.application.ports.travel_session import TravelSessionStore
from src.domain.entities.travel_session import (
    MAX_TURNS,
    TTL_HOURS,
    TravelSession,
)
from src.domain.services.travel_slots import (
    extract_slots,
    is_cancel,
    is_new_trip,
    is_restart,
)

# 上一版行程塞回 prompt 时截多长。一份两天的行程渲染出来 ~600 字，1400 够用；
# 再长就是模型把话说多了 —— 截断并说明（别让它以为那就是全部）。
PLAN_CONTEXT_CHARS = 1400


@dataclass(frozen=True)
class TravelUpdate:
    """`observe` 的结果：并完之后的状态 + 这一下值得说出来的一句（进流水/告警）。"""

    session: TravelSession
    warnings: tuple[str, ...] = ()
    restarted: bool = False


class TravelMemoryUseCase:
    def __init__(
        self,
        store: TravelSessionStore,
        *,
        ttl_hours: int = TTL_HOURS,
        max_turns: int = MAX_TURNS,
    ) -> None:
        self._store = store
        self._ttl = timedelta(hours=ttl_hours)
        self._max_turns = max_turns

    # ---- 读 ----

    def recall(self, chat_id: str, *, now: datetime | None = None) -> TravelSession | None:
        """这个会话进行中的那一趟；过期了顺手清掉（**不把过期的东西喂给模型**）。"""
        if not chat_id:
            return None
        now = now or datetime.now()
        session = self._store.get(chat_id)
        if session is None:
            return None
        if not session.alive(now):
            self._store.clear(chat_id)
            return None
        return session

    def note(self, chat_id: str, *, now: datetime | None = None) -> str:
        """给主 Agent / 路由看的一行字；没有进行中的行程就是空串。

        **槽位空着也要说**（「刚开了个头」）：不然第一句没抽出槽位（「帮我安排个
        旅游」）之后，这一趟就不算「进行中」了 —— 「算了」不会回到行程链，主 Agent
        也不知道有这趟。**带上联系人**：主 Agent 要把这个称呼原样交给 `travel_agent`，
        那一格 `contact` 是必填的。

        **这里不删过期行**：它可能跑在入口的只读连接上（`travel_note`），
        写一下就会抛异常；过期了当没有就够了，真清理是 `recall` / `purge` 的事。
        """
        if not chat_id:
            return ""
        session = self._store.get(chat_id)
        if session is None or not session.alive(now or datetime.now()):
            return ""
        summary = session.slots.summary()
        who = f"给{session.contact}排的" if session.contact else ""
        detail = summary or "刚开了个头"
        return f"进行中的行程：{who}（{detail}）" if who else f"进行中的行程：{detail}"

    # ---- 写 ----

    def observe(
        self, chat_id: str, *, contact: str, text: str, now: datetime | None = None
    ) -> TravelUpdate | None:
        """把这一句话并进这趟行程（没有就新开一趟）。取消句不在这儿处理 ——
        `forget` 是显式的一步，谁接待谁决定要不要清（入口要回一句话）。"""
        if not chat_id:
            return None
        now = now or datetime.now()
        old = self.recall(chat_id, now=now)
        fresh = extract_slots(text)
        warnings: list[str] = []
        restarted = False

        if old is not None and (is_restart(text) or is_new_trip(old.slots, fresh)):
            # 另起一趟：槽位/原文/上一版全清，**联系人留着**（"换个地方"不用重新认人）
            reason = "你说重新规划" if is_restart(text) else (
                f"目的地从{old.slots.destination}换成{fresh.destination}"
            )
            warnings.append(f"上一趟（{old.slots.summary() or '还没定'}）作废了：{reason}")
            contact = contact or old.contact
            old = None
            restarted = True

        slots = old.slots.merged(fresh) if old is not None else fresh
        turns = list(old.turns) if old is not None else []
        line = f"我：{text.strip()}"
        # **同一句连续说两遍只记一轮**：一次运行里主 Agent 可能把同一个
        # `travel_agent` 调两次，同一个 `user_text` 会各记一遍 —— 窗口本来就只有 6 轮。
        if not turns or turns[-1] != line:
            turns.append(line)
        turns, dropped = self._trim(turns)
        if dropped:
            warnings.append(
                f"更早的 {dropped} 轮已经不在窗口里了（只留最近 {self._max_turns} 轮）——"
                "要它一直记着的话，把要求再说一句"
            )

        session = TravelSession(
            chat_id=chat_id,
            contact=contact or (old.contact if old is not None else ""),
            slots=slots,
            turns=tuple(turns),
            plan_text=old.plan_text if old is not None else "",
            status="collecting",
            updated_at=now,
            expires_at=now + self._ttl,
        )
        self._store.save(session)
        return TravelUpdate(session=session, warnings=tuple(warnings), restarted=restarted)

    def remember(
        self,
        chat_id: str,
        *,
        contact: str,
        plan_text: str,
        now: datetime | None = None,
    ) -> TravelSession | None:
        """排完之后把这一版记下来：下一轮"把酒店换成民宿"就是在这版上改。"""
        if not chat_id:
            return None
        now = now or datetime.now()
        session = self.recall(chat_id, now=now) or TravelSession(chat_id=chat_id)
        # **不再往 turns 里塞一行「行程：…」**（2026-10-27）：上一版整份就在
        # `plan_text` 里，`block()` 本来就会摆出来；再占一轮窗口，6 轮里有一半
        # 是计划头，用户早先说的条件反而更快滑出去。
        saved = TravelSession(
            chat_id=chat_id,
            contact=contact or session.contact,
            slots=session.slots,
            turns=session.turns,
            plan_text=(plan_text or "")[:PLAN_CONTEXT_CHARS * 2],
            status="planned",
            updated_at=now,
            expires_at=now + self._ttl,
        )
        self._store.save(saved)
        return saved

    def forget(self, chat_id: str) -> None:
        if chat_id:
            self._store.clear(chat_id)

    def is_cancel(self, text: str) -> bool:
        return is_cancel(text)

    # ---- 给模型看的那几行 ----

    def block(self, session: TravelSession | None) -> str:
        """这趟行程的上下文（由入口拼进 `context`，给排行程那个模型看）。"""
        if session is None:
            return ""
        lines: list[str] = ["[这一趟之前已经说过]"]
        summary = session.slots.summary()
        if summary:
            lines.append(f"已定：{summary}")
        if session.plan_text:
            text = session.plan_text
            if len(text) > PLAN_CONTEXT_CHARS:
                text = text[:PLAN_CONTEXT_CHARS] + "\n（后面截掉了）"
            lines.append("上一版行程（**要改就在它上面改，别从头再排一遍**）：\n" + text)
        recent = session.recent(self._max_turns)
        if recent:
            lines.append("最近几轮：\n" + "\n".join(recent))
        return "\n".join(lines) if len(lines) > 1 else ""

    # ---- 内部 ----

    def _trim(self, turns: list[str]) -> tuple[list[str], int]:
        # `max_turns<=0` 当 1：不然 `turns[-0:]` 是整张表，永远不会滑出窗口
        keep = max(1, self._max_turns)
        if len(turns) <= keep:
            return turns, 0
        dropped = len(turns) - keep
        return turns[-keep:], dropped


__all__ = ["PLAN_CONTEXT_CHARS", "TravelMemoryUseCase", "TravelUpdate"]
