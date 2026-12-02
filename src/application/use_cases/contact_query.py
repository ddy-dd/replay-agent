# src/application/use_cases/contact_query.py
"""查联系人 —— 从"我妈"/"老妈"这种称呼，找到具体会话，并给出当面对话。

这一层不调模型，纯查库：把"怎么回 xx"里的 xx 落实成一个会话，
再把该看的东西（画像 + 最近的对话 + 对方还在等回复的消息）取出来。

**名字解析宁可不猜**：命中多个候选时返回 None，由调用方列出来让用户选。
猜错人比问一句糟糕得多 —— 回复建议发错人是要出事的。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from src.application.use_cases.message_reader import read_all, read_tail
from src.domain.entities.chat_message import ChatMessage, SenderRole
from src.domain.entities.chat_session import ChatSession, SessionRef
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.fact import Fact
from src.domain.repositories.message_repo import MessageRepository
from src.domain.repositories.profile_repo import FactEvidence, ProfileRepository
from src.domain.services.analysis_scope import local_only_reason, reaches_agent
from src.domain.services.memory import MemoryItem, MemorySelection, select_memories
from src.domain.services.text_search import query_terms, score_text

KEYWORD_LIMIT = 5          # 模糊匹配最多列几个候选
# 找人的时候扫多少个会话（题面普查也用这个数）。**不是分页**，是"一次看这么多"：
# 库里会话多了要往上调，但调了就得多扫几遍全表 —— 它跟 KEYWORD_LIMIT 不一样，
# 那个是显示的条数，这个是干活的量。
SESSION_SCAN = 500
# 判断"对方在不在等我回"时至少看最近多少条。`context` 可能被设成 0（只要结论、
# 不要上下文），但"我最后一条之后对方说了什么"还是得从这段窗口里找。
PENDING_WINDOW = 20
# 取记忆时一次读多少条事实。跟 SESSION_SCAN 一个意思：这是"干活的量"，不是显示条数 ——
# 真正的取舍在 `select_memories`（哪些进 prompt），这里只是别把几千条一次读进内存。
MEMORY_SCAN = 500
_SPACES = re.compile(r"[\s 　]+")


@dataclass(frozen=True)
class SessionMatch:
    """命中的会话，以及凭什么命中（用来跟用户解释）。"""

    session: ChatSession
    score: float
    reason: str


@dataclass(frozen=True)
class PendingReply:
    """对方还在等我回话的部分。"""

    session: ChatSession
    waiting: tuple[ChatMessage, ...]    # 我最后一条之后对方发的消息
    my_last: ChatMessage | None         # 我最后一条（可能很久以前）
    context: tuple[ChatMessage, ...]    # 最近的一段对话，供模型当上下文
    # 这段对话能不能推给 agent。群聊永远是 False —— 见 domain/services/analysis_scope.py。
    # 放在这里是因为这就是"我该怎么回"这条链的入口，边界得卡在场的地方。
    agent_eligible: bool = True
    local_only_reason: str | None = None
    # 评测回放时的"历史时刻"（答案那条消息的时间）。有值就表示这次只能看这之前
    # 发生的事 —— 画像、我的画像、记忆都得按这个时刻取，不能取最新版。
    as_of: datetime | None = None

    @property
    def needs_reply(self) -> bool:
        return bool(self.waiting)


@dataclass(frozen=True)
class Resolution:
    """认人的**一次**结果 —— 命中就 `match` 有值；没命中时 `candidates` 用来解释。

    撞车和查无此人要分开：撞车是"有好几个像的，让用户选"，查无此人是"真的没有"。
    `candidates` 空 = 查无此人；非空 = 撞车。调用方（`prepare` / 搜记忆 / 旅游）
    直接拿这份结果，别再自己 `match` 一遍。
    """

    match: SessionMatch | None
    candidates: tuple[SessionMatch, ...] = ()


class ContactQueryUseCase:
    def __init__(
        self,
        *,
        messages: MessageRepository,
        profiles: ProfileRepository | None = None,
    ) -> None:
        self._messages = messages
        self._profiles = profiles

    # ---- 名字 -> 会话 ----

    def sessions(self, limit: int = SESSION_SCAN) -> list[ChatSession]:
        """本地已同步的会话（最近聊过的排前面）。

        "扫哪些会话"就这一处定义 —— 找人和题面普查都得站在同一个池子上：分两处
        写、调到不一样，"查得到这个人"和"数得到他的题"就会对不上。
        """
        return self._messages.list_sessions(limit=limit)

    def message_count(self, session_id: str) -> int:
        """某个聊天本地存了多少条消息（普查要"一万条里只有五道题"这种话才说得出口）。"""
        return self._messages.count_messages(session_id)

    def match(self, name: str, limit: int = KEYWORD_LIMIT) -> list[SessionMatch]:
        """按称呼找会话，得分从高到低。

        **扫的是窄投影**（4 列，不含预览正文），命中之后才按 id 取完整会话 ——
        认人是热路径，没必要把几百行的正文都拉进内存。
        """
        query = _normalize(name)
        if not query:
            return []

        scored: list[tuple[float, str, SessionRef]] = []
        for ref in self._messages.list_session_refs(limit=SESSION_SCAN):
            score, reason = _score(query, ref)
            if score > 0:
                scored.append((score, reason, ref))

        # 同分时优先"最近有话说"的会话：未读多的、最近聊过天的。
        # `last_message_time` 可能是 None（老会话没时间戳），排最后。
        scored.sort(
            key=lambda item: (
                -item[0],
                -item[2].unread_count,
                -(
                    item[2].last_message_time.timestamp()
                    if item[2].last_message_time is not None
                    else float("-inf")
                ),
            )
        )
        matches: list[SessionMatch] = []
        for score, reason, ref in scored[:limit]:
            session = self._messages.get_session(ref.session_id)
            if session is not None:
                matches.append(SessionMatch(session=session, score=score, reason=reason))
        return matches

    def lookup(self, name: str, limit: int = KEYWORD_LIMIT) -> Resolution:
        """认一次，把"命中/撞车/查无此人"一起带回去。

        调用方别再自己 `match` 第二遍 —— 候选就在 `candidates` 里。
        """
        matches = self.match(name, limit=limit)
        return Resolution(match=_pick(matches), candidates=tuple(matches))

    def resolve(self, name: str) -> SessionMatch | None:
        """唯一命中才返回；有歧义返回 None（宁可问一句，也别猜错人）。"""
        return self.lookup(name).match

    # ---- 会话内容 ----

    def session(self, session_id: str) -> ChatSession | None:
        """按 ID 取会话。调用方已经知道 ID 时（企业微信那边就是）不必再走名字匹配。"""
        return self._messages.get_session(session_id)

    def recent_context(self, session_id: str, limit: int = 30) -> tuple[ChatMessage, ...]:
        return tuple(read_tail(self._messages, session_id, limit))

    def pending_reply(
        self,
        session: ChatSession,
        context: int = 30,
        *,
        before_message_id: str | None = None,
    ) -> PendingReply | None:
        """对方最后发了话、我还没回 —— 这就是"我该怎么回"要处理的东西。

        **要会话对象，不要 id**：调用方认人之后本来就有它，传 id 只会在这里再查
        一次库，把"多查一次"藏进一个看起来只是判定的方法里。

        正常路径**只读最近一段**（`max(context, PENDING_WINDOW)`）：判断"谁在等我回"
        用不到几十条以前的旧账，`waiting` 也应该是 `context` 的尾巴 —— 不再把整个
        会话读进内存。`before_message_id` 是评测回放，要精确截在某一刻，仍然读全量
        （离线路径，不在热路径上）。

        **找不到那条消息时返回 None，绝不退回"照现在算"**：那等于把答案当上下文
        喂进 prompt，评测会虚高，而且从结果上看不出哪里不对。
        """
        as_of: datetime | None = None
        if before_message_id is not None:
            messages = read_all(self._messages, session.session_id)
            cut = next(
                (i for i, m in enumerate(messages) if m.message_id == before_message_id), None
            )
            if cut is None:
                return None
            # 答案那条的时间就是"当时"。**消息截断只是第一步**：画像和记忆
            # 取最新版一样会把后来才知道的事漏进来（见 ReplyEvalUseCase）。
            as_of = messages[cut].timestamp
            messages = messages[:cut]
        else:
            messages = read_tail(
                self._messages, session.session_id, max(context, PENDING_WINDOW)
            )

        my_last_index = -1
        for index, message in enumerate(messages):
            if message.sender_role is SenderRole.USER:
                my_last_index = index
        waiting = tuple(m for m in messages[my_last_index + 1 :] if m.sender_role is not SenderRole.USER)
        my_last = messages[my_last_index] if my_last_index >= 0 else None
        # context<=0 是"不要上下文"，得显式挡掉 —— **不能直接写 messages[-context:]**：
        # context=0 时 `-0` 就是 `0`，那行会变成 messages[0:]，把**整个会话**塞进 prompt
        # （10848 条的那个会话足以一次顶爆上下文）；负数更糟，messages[-(-5):] = messages[5:]，
        # 同样是取走大半段。这个坑踩过一次：想关掉上下文，结果是把上下文放到最大。
        context_tail = tuple(messages[-context:]) if messages and context > 0 else ()
        return PendingReply(
            session=session,
            waiting=waiting,
            my_last=my_last,
            context=context_tail,
            # 边界卡在这里：群聊会话内容永不推给 agent（规则在 domain，这里只是执行）
            agent_eligible=reaches_agent(session),
            local_only_reason=local_only_reason(session),
            as_of=as_of,
        )

    # ---- 画像 ----

    def profile(
        self, session_id: str, *, before: datetime | None = None
    ) -> ContactProfile | None:
        # profiles 可以不给 —— 只做名字匹配 / 待回复判定时用不上画像
        if self._profiles is None:
            return None
        return self._profiles.get_contact_profile(session_id, before=before)

    def memory(
        self, session_id: str, *, scan: int = MEMORY_SCAN, before: datetime | None = None
    ) -> MemorySelection:
        """我记得的、这个人说过的事 —— 画像装不下的那些细节。

        只从 `profile_fact` 里取（**那是花钱抽过一次的**，这里不重抽、不调模型）。
        排序和取舍都在 `domain/services/memory.py`：按时间倒序、装不下就砍最旧的。

        `before` 是回放口径：只要那个时刻之前发生的事（见 `PendingReply.as_of`）。

        取不到（没给画像库）就返回空的 —— **空和"查了没有"对调用方是一回事**，
        报告里都会说成"还没记下过这个人的事"，不会假装查到过。
        """
        if self._profiles is None:
            return MemorySelection()
        facts = self._profiles.list_facts(
            session_id, limit=scan, newest_first=True, before=before
        )
        return select_memories(
            facts, total=self._profiles.count_facts(session_id, before=before)
        )

    def search_facts(
        self,
        session_id: str,
        query: str,
        *,
        k: int = 8,
        scan: int = MEMORY_SCAN,
        before: datetime | None = None,
    ) -> tuple[list[MemoryItem], int]:
        """没配嵌入时的关键词检索 —— 工具 `search_memory` 的退化路。

        按"问句里的词（含两字切片）在事实里出现多少次"排，不调模型、不算钱。
        **只在这个人的事实里找**；`before` 是评测回放口径，绝不看未来。
        返回 `(命中的条目, 一共翻了多少条)`。
        """
        if self._profiles is None:
            return [], 0
        facts = self._profiles.list_facts(
            session_id, limit=scan, newest_first=True, before=before
        )
        terms = query_terms(query)
        if not terms:
            return [], len(facts)
        scored: list[tuple[int, Fact]] = []
        for fact in facts:
            text = (fact.statement or "").casefold()
            score = score_text(text, terms)
            if score:
                scored.append((score, fact))
        # 同分时新的在前：`list_facts` 已经是新的在前，稳定排序会保住这个顺序。
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [MemoryItem.from_fact(fact) for _score, fact in scored[:k]], len(facts)

    def evidence_of(self, fact_ids: Sequence[str]) -> dict[str, FactEvidence]:
        """这几条事实**各自对应哪几条消息**（用来把聊天原文取回来）。

        `profile_fact.evidence_ids` 是抽这条结论时读过的那批消息；如果抽取那一步
        指名了具体哪几条撑住它（`quote_ids`），就优先用那个 —— 那个更准
        （`picked=True` 时就是"就这几条"，不再挑）。
        """
        if self._profiles is None:
            return {}
        return self._profiles.evidence_of(fact_ids)

    def messages_by_ids(self, message_ids: Sequence[str]) -> list[ChatMessage]:
        """**按 id 取聊天原文**（不是按关键词搜）。

        id 来自 `evidence_of`，也就是"这条结论是从哪几条消息读出来的" —— 取回来的是
        有出处的原文，不是碰巧含同一个词的句子。
        """
        return self._messages.messages_by_ids(message_ids)

    def user_profile(self, *, before: datetime | None = None):
        if self._profiles is None:
            return None
        return self._profiles.get_user_profile(before=before)


# ---------------------------------------------------------------- 名字匹配

def _pick(matches: Sequence[SessionMatch]) -> SessionMatch | None:
    """从候选里挑唯一命中；最高分并列就返回 None（歧义，不猜）。"""
    if not matches:
        return None
    if len(matches) > 1 and matches[1].score == matches[0].score:
        return None
    return matches[0]


def _normalize(text: str) -> str:
    return _SPACES.sub("", text or "").strip().casefold()


def _score(query: str, ref: SessionRef) -> tuple[float, str]:
    """给一个会话打命中分。返回 0 表示不沾边。

    备注名/群名往往很长（"张阿姨（小区团购）"），所以子串命中就够了，
    但**必须让精确匹配分最高**，否则"妈妈"会被"妈妈的朋友"抢走。
    """
    session_id = _normalize(ref.session_id)
    display = _normalize(ref.display_name)
    if not display and not session_id:
        return 0.0, ""
    if query == session_id:
        return 1.0, "会话 ID 完全一致"
    if query == display:
        return 1.0, "名字完全一致"
    if display and query in display:
        return 0.8, f"名字包含「{query}」"
    if session_id.startswith(query) or query in session_id:
        return 0.6, "会话 ID 命中"
    if display and display in query:
        return 0.5, f"「{query}」包含这个名字"
    return 0.0, ""
