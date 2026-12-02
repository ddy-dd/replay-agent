# src/application/use_cases/reply_suggestion.py
"""第二条线：问 agent"这条消息我该怎么回"。

分成两步是**故意的**：

- `prepare()` 认人、取画像、把材料打成包。可以随时重跑，也用来在花大钱之前先把
  "人认错了""根本没东西可回"这类问题挡住。**配了嵌入之后它不再完全不花钱** ——
  要从记忆里按相关度捞，就得把这句话嵌一次（几分钱，远小于出候选那一步）。
  没配嵌入就退回按时间全塞，一分钱不花。
- `advise()` 才调模型。

两步分开还有两个用处：**评测**（拿已知答案的对话跑一遍，看它猜不猜得准）可以直接
喂 prepare 的结果；以后企业微信那条链先回"收到，正在想"、再异步出结果，也正好卡在
这条缝上。

材料缺了什么要**一路带着走**（进 `ReplyBrief.warnings`，最后写进 prompt），
而不是在拼 prompt 那一步悄悄消失 —— 悄悄消失的后果是模型对着半张画像言之凿凿。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime

from src.application.dtos.reply_result import ReplyAdvice, ReplyBrief, ToolTrace
from src.application.ports.embedding import EmbeddingError
from src.application.ports.llm_client import LlmError
from src.application.ports.reply_advisor import ReplyAdvisor
from src.application.ports.vector_store import VectorStoreError
from src.application.use_cases.contact_query import (
    ContactQueryUseCase,
    Resolution,
    SessionMatch,
)
from src.application.use_cases.memory_recall import MemoryRecallUseCase, joined_query
from src.application.use_cases.reply_memory_tool import SearchMemoryTool
from src.domain.entities.chat_message import ChatMessage
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.reply_suggestion import AdviceBasis
from src.domain.entities.user_profile import UserProfile
from src.domain.services.analysis_scope import local_only_reason
from src.domain.services.memory import MemoryMode, MemorySelection

DEFAULT_COUNT = 3
DEFAULT_CONTEXT = 20
KEYWORD_LIMIT = 5        # 名字撞车时最多列几个候选
# 跟 profile_refresh 同一个口径：对方看不到内容的消息（语音/图片/文件）占比过高
# 时，"TA 话少"多半是我们看不见，不是 TA 冷淡 —— 这句话得跟着材料一起进 prompt。
OPAQUE_WARN_RATIO = 0.3


class ReplySuggestionUseCase:
    """从"我该怎么回 xx"到几条候选回复。"""

    def __init__(
        self,
        *,
        query: ContactQueryUseCase,
        advisor: ReplyAdvisor,
        recall: MemoryRecallUseCase | None = None,
    ) -> None:
        self._query = query
        self._advisor = advisor
        # 记忆怎么取：给了 `recall` 就按"跟这句话的相关度"捞（要一次嵌入调用），
        # 没给就按时间全塞（**没配嵌入时的退化路，也是今天的行为**）。
        self._recall = recall

    @property
    def model(self) -> str:
        """在写候选的是谁（评测要把这个记进报告，不然分不清是哪一版出的分）。"""
        return self._advisor.model

    @property
    def recall(self) -> MemoryRecallUseCase | None:
        """按相关度捞记忆的那一格（没配嵌入就是 None，退回按时间全塞）。"""
        return self._recall

    # ------------------------------------------------------------ 认人（不花钱）

    def resolve(self, name: str) -> SessionMatch | None:
        """唯一命中才返回；有歧义返回 None —— 宁可问一句，也别猜错人。"""
        return self._query.resolve(name)

    def candidates(self, name: str, limit: int = KEYWORD_LIMIT) -> list[SessionMatch]:
        return self._query.match(name, limit=limit)

    def lookup(self, name: str, limit: int = KEYWORD_LIMIT) -> Resolution:
        """认一次，把"命中 / 撞车 / 查无此人"一起带回来。

        入口先拿它（要按认出来的人做同步），再把同一份结果传给 `prepare` ——
        别在 `prepare` 里再认一遍。
        """
        return self._query.lookup(name, limit=limit)

    # ------------------------------------------------------------ 第一步：备料

    def prepare(
        self,
        name: str = "",
        *,
        session: ChatSession | None = None,
        session_id: str | None = None,
        resolution: Resolution | None = None,
        said: str = "",
        context: int = DEFAULT_CONTEXT,
        before_message_id: str | None = None,
        focus: str = "",
    ) -> ReplyBrief:
        """把回答所需的材料取齐。不调模型。

        `said` 是你给的**要回的那句**（企业微信那边就是它）。不给就退回库里的
        "对方还在等我回什么"。

        `focus` 是你指定的**重点**（「帮我回复小红 关于借钱」里那半截）。它跟 `said`
        是两回事：`said` 是"对方说了什么"，`focus` 是"这次我想聊哪件事"。空着完全正常。

        `before_message_id` 是给评测用的：只看到那条消息为止（那条就是答案）。

        **会话对象只取一次**：调用方认过人就把 `resolution`（或 `session`）递进来，
        这里不再按名字/按 id 回查；`session_id` 是评测那条"只给 id"的路。
        """
        asked = (name or "").strip()
        focus = (focus or "").strip()

        if session is None:
            if resolution is not None:
                if resolution.match is None:
                    return self._unresolved(asked, said, focus, resolution.candidates)
                session = resolution.match.session
            elif session_id is not None:
                session = self._query.session(session_id)
                if session is None:
                    return ReplyBrief(
                        asked_for=asked, contact=asked, session_id=session_id, said=said,
                        focus=focus,
                        blocked_reason=f"本地没有会话 {session_id}（先跑一次 sync）",
                    )
            else:
                result = self._query.lookup(asked)
                if result.match is None:
                    return self._unresolved(asked, said, focus, result.candidates)
                session = result.match.session

        if session.is_group:
            # 边界在 domain/services/analysis_scope.py 里，这里只是执行它：
            # 群里多个人混着说，推给模型既贵又容易张冠李戴。
            return ReplyBrief(
                asked_for=asked,
                contact=session.display_name,
                session_id=session.session_id,
                is_group=True,
                known=True,
                said=said,
                focus=focus,
                blocked_reason=local_only_reason(session) or "群聊会话不推给 agent",
            )

        pending = self._query.pending_reply(
            session, context=context, before_message_id=before_message_id
        )
        if pending is None:
            reason = (
                f"库里找不到那条消息（{before_message_id}）—— 不敢拿现在当过去"
                if before_message_id
                else "本地没有这个会话的消息（先同步一次）"
            )
            return ReplyBrief(
                asked_for=asked, contact=session.display_name, session_id=session.session_id,
                known=True, said=said, focus=focus, blocked_reason=reason,
            )

        # 要回的那句话 / 拿什么去检索记忆（**两条不一样**：检索时对方等我回的那几条
        # 也是信息，但 `reply_to` 本身就是它们的时候不能算两遍）
        if said.strip():
            reply_to = said.strip()
            question = joined_query(reply_to, pending.waiting)
        else:
            reply_to = _join_waiting(pending.waiting)
            question = reply_to
        if focus:
            # 重点**一起嵌**：用户说「关于借钱」时，「借钱」正是最该拿去检索记忆的那个词
            # （要回的那几句里未必出现它）。挂在前面，判别相关性的信息更多。
            question = f"{focus} {question}".strip()
        if not reply_to and focus:
            # 库里没有在等我回的话，但用户给了「重点」：**把它当成要回的那句**。
            # 「回复小王，周末来不来」这种写法里，逗号后面那截本来就是原话，
            # 只是死规则把它归到了 focus。总比挡下来强（企业微信那边只会回一句
            # "对方没有在等我回话"，用户还得再发一遍）。
            reply_to = focus
        if not reply_to:
            # 这两句会被原样发到用户眼前（企业微信那边也是），所以**不提 `--said` 这个
            # 说法本身**，只说"把要回的那句给我" —— 命令行上是什么开关，写在 --help 里。
            reason = (
                "对方没有在等我回话（最后说话的是我），也没告诉我要回哪一句 —— "
                "把要回的那句一并告诉我"
                if pending.my_last is not None
                else "这个会话里还没人说过话，也没告诉我要回哪一句"
            )
            return ReplyBrief(
                asked_for=asked, contact=session.display_name, session_id=session.session_id,
                known=True, context=pending.context, focus=focus, blocked_reason=reason,
            )

        # 回放（评测）时 `as_of` 是答案那条消息的时间：画像 / 我的画像 / 记忆
        # 都只取那之前的东西。只截消息是不够的 —— 画像和事实是"后来"才抽的，
        # 取最新版照样把答案里的信息漏回 prompt，分数会虚高。
        replay_at = pending.as_of
        profile = self._query.profile(session.session_id, before=replay_at)
        user_profile = self._query.user_profile(before=replay_at)
        memory, memory_warning = self._memory(
            session.session_id, question, before=replay_at
        )
        warnings = list(_quality_warnings(profile, user_profile))
        if memory_warning:
            warnings.append(memory_warning)
        if memory.stale:
            # 索引跟事实对不上（灌库是手动的一步）：这次查到的只是"索引里有的那些"。
            # 不说的话，模型会把"没查出来"当成"没发生过" —— 两个方向都说得含糊一点，
            # 别让模型自己去猜是少了还是多了
            warnings.append(
                f"关于 {session.display_name} 的记忆索引跟事实对不上"
                f"（索引 {memory.indexed} 条 / 事实 {memory.total} 条）—— "
                f"这次带的是索引里有的那些，不一定全；重灌一次就对齐了"
            )
        if memory.dropped:
            # 没带进来的那部分**必须说出来**：不说的话，模型会把"没看到"当成"没发生"
            if memory.mode is MemoryMode.RECALL:
                warnings.append(
                    f"关于 {session.display_name} 的事库里一共有 {memory.total} 条，"
                    f"这次按跟这句话的相关度带了 {len(memory.items)} 条"
                    f"（其余 {memory.dropped} 条还在，需要就翻后台）—— 别把没带进来的当成没发生"
                )
            else:
                warnings.append(
                    f"关于 {session.display_name} 的事还有 {memory.dropped} 条更早的没带进来"
                    f"（这次只带了最近的 {len(memory.items)} 条）—— 别把没看到当成没发生"
                )
        return ReplyBrief(
            asked_for=asked,
            contact=session.display_name,
            session_id=session.session_id,
            known=True,
            profile=profile,
            user_profile=user_profile,
            memory=memory,
            memory_query=question,
            context=pending.context,
            waiting=pending.waiting,
            said=reply_to,
            focus=focus,
            basis=_basis_of(profile, user_profile),
            warnings=tuple(warnings),
            replay_before=replay_at,
        )

    def _memory(
        self, session_id: str, question: str, *, before: datetime | None = None
    ) -> tuple[MemorySelection, str | None]:
        """这次带哪些记忆进去，以及要不要为"没走成检索"报一句。

        配了嵌入 → 按这句话检索；没配 → 按时间全塞。**检索挂了就退回全塞，
        而不是抛出去把整条链打断**：记忆只是材料里的一格，缺了照样能出候选 ——
        但退回这件事得写进 warnings，不然报告上写着"按这句话检索"、给的却是最近的，
        谁也看不出来。

        `before` 有值（评测回放）时**不走检索**：向量库里是今天的事实，按相关度
        捞不分时间，捞出来的就是"答案那时候还不存在的事"。老老实实按时间取
        那之前的。
        """
        if before is not None:
            return self._query.memory(session_id, before=before), None
        if self._recall is None:
            return self._query.memory(session_id), None
        try:
            return self._recall.recall(session_id, question), None
        except (EmbeddingError, VectorStoreError) as e:
            fell_back = self._query.memory(session_id)
            return fell_back, (
                f"按这句话检索记忆没成功（{e}）—— 这次退回按时间全带，"
                f"只看得到最近的 {len(fell_back.items)} 条"
            )

    def _unresolved(
        self,
        asked: str,
        said: str,
        focus: str = "",
        candidates: Sequence[SessionMatch] = (),
    ) -> ReplyBrief:
        """名字没解析出唯一的人：要么撞车，要么查无此人。

        `candidates` 是 `lookup` 已经扫出来的那份 —— 这里不再查第二遍。
        """
        if candidates:
            return ReplyBrief(
                asked_for=asked,
                contact=asked,
                said=said,
                focus=focus,
                candidates=tuple(item.session.display_name for item in candidates),
                warnings=("这个名字匹配到多个会话，选一个再来（猜错人比多问一句糟糕得多）",),
            )
        return self._stranger(asked, said, focus)

    def _stranger(self, asked: str, said: str, focus: str = "") -> ReplyBrief:
        """库里一个人都不像 —— 可能真是新加的联系人，也可能是名字打错了。

        两种都不该拦着不让问：新人的做法本来就是"结合实际情况 + 我的默认画像"。
        """
        user_profile = self._query.user_profile()
        reply_to = said.strip()
        if not reply_to:
            return ReplyBrief(
                asked_for=asked,
                contact=asked,
                focus=focus,
                blocked_reason=(
                    f"本地没有「{asked}」这个人。要按生人来分析，就把对方说了什么"
                    f"一并告诉我；如果名字打错了，用更完整的称呼再试"
                ),
            )
        warnings = [
            "本地没有这个人的记录，按生人处理"
            + ("（用了我的默认画像）" if user_profile is not None else "")
        ]
        if user_profile is None:
            warnings.append("连我自己的画像都还没有 —— 只能靠这一句话判断")
        return ReplyBrief(
            asked_for=asked,
            contact=asked,
            known=False,
            said=reply_to,
            focus=focus,
            user_profile=user_profile,
            basis=_basis_of(None, user_profile),
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------ 第二步：出建议

    def advise(
        self,
        brief: ReplyBrief,
        *,
        count: int = DEFAULT_COUNT,
        on_tool: Callable[[ToolTrace], None] | None = None,
    ) -> ReplyAdvice:
        """调模型要候选。走不通就在 warnings 里说清楚，不抛异常。

        `on_tool` 在模型每查完一次记忆时回调一次（入口拿它发进度）。工具只在
        认出了具体会话时给 —— 生人没有 `session_id`，没有"这个人的旧事"可查。
        """
        if brief.blocked:
            return ReplyAdvice(brief=brief, basis=brief.basis, warnings=(brief.blocked_reason,))
        if brief.needs_clarification:
            return ReplyAdvice(
                brief=brief, basis=brief.basis,
                warnings=("名字匹配到多个人，先确认是谁再来", *brief.warnings),
            )
        if not brief.said.strip():
            return ReplyAdvice(brief=brief, basis=brief.basis, warnings=("没有要回的话",))

        start = time.monotonic()
        tools = (
            (
                SearchMemoryTool(
                    session_id=brief.session_id,
                    query=self._query,
                    recall=self._recall,
                    before=brief.replay_before,
                    exclude=brief.memory.items if brief.memory is not None else (),
                ),
            )
            if brief.session_id
            else ()
        )
        try:
            draft = self._advisor.suggest(
                brief, count=count, tools=tools, on_tool=on_tool
            )
        except LlmError as e:
            # 一次失败不该让整条链崩掉 —— 跟画像刷新同一个处理方式：说清楚，下次再来
            return ReplyAdvice(
                brief=brief, basis=brief.basis, model=self._advisor.model,
                elapsed_ms=_elapsed_ms(start),
                warnings=(*brief.warnings, f"模型调用失败：{e}"),
            )
        warnings = [*brief.warnings, *draft.warnings]
        if not draft.suggestions and not draft.refusal:
            warnings.append("模型这次一条都没写出来（不是出错），可以再试一次")
        return ReplyAdvice(
            brief=brief,
            suggestions=draft.suggestions,
            basis=brief.basis,
            refusal=draft.refusal,
            model=self._advisor.model,
            elapsed_ms=_elapsed_ms(start),
            warnings=tuple(warnings),
            tool_calls=draft.tool_calls,
            model_calls=draft.model_calls,
        )

    def suggest(
        self,
        name: str = "",
        *,
        session_id: str | None = None,
        said: str = "",
        count: int = DEFAULT_COUNT,
        context: int = DEFAULT_CONTEXT,
        before_message_id: str | None = None,
        focus: str = "",
        on_tool: Callable[[ToolTrace], None] | None = None,
    ) -> ReplyAdvice:
        """一步到位（命令行、以后的企业微信都用这个）。"""
        brief = self.prepare(
            name, session_id=session_id, said=said, context=context,
            before_message_id=before_message_id, focus=focus,
        )
        return self.advise(brief, count=count, on_tool=on_tool)


# ---------------------------------------------------------------- 内部

def _basis_of(
    profile: ContactProfile | None, user_profile: UserProfile | None
) -> AdviceBasis:
    """建议的底气从哪来。

    分界线是**有没有「我对 TA 的态度」**，不是有没有这个人的画像 —— 同一个人对不同
    的联系人是不同的样子，只有那一栏在，才算真的了解"我对这个人是什么样"。
    没有就退到默认画像兜底（用户的原话：那份是给新联系人和聊太少的人用的）。
    """
    if profile is not None and profile.attitude is not None:
        return AdviceBasis.CONTACT
    if user_profile is not None:
        return AdviceBasis.USER
    return AdviceBasis.NONE


def _quality_warnings(
    profile: ContactProfile | None, user_profile: UserProfile | None
) -> list[str]:
    """材料有哪些窟窿。这些会一路进 prompt，让模型知道该收敛到什么程度。"""
    warnings: list[str] = []
    has_attitude = profile is not None and profile.attitude is not None
    if profile is None:
        warnings.append("这个人还没有画像（先跑一次画像刷新会准很多），这次用我的默认画像兜底")
    elif not has_attitude:
        warnings.append(
            "这个人的画像里还没有「我对 TA 的态度」（聊天太少还判断不出），"
            "这次用我的默认画像兜底"
        )
    else:
        if profile.confidence == "low":
            warnings.append(
                f"这个人的画像证据很少（{profile.evidence_messages} 条消息 / "
                f"{profile.evidence_facts} 条事实），别把它当铁律"
            )
        if profile.stats.their_opaque_ratio >= OPAQUE_WARN_RATIO:
            warnings.append(
                f"TA 有 {profile.stats.their_opaque_ratio:.0%} 的消息是语音/图片/文件，"
                f"内容看不到 —— 别把「话少」当成结论"
            )
    if not has_attitude and user_profile is None:
        warnings.append("连我自己的默认画像都还没有（先跑 refresh-user），不知道我平时怎么说话")
    return warnings


def _join_waiting(waiting: Sequence[ChatMessage]) -> str:
    """把对方等回复的几条合成一句要回的话。只取最后几条，太老的跟这次没关系。"""
    parts = [m.content.strip() for m in waiting if (m.content or "").strip()]
    return " / ".join(parts[-6:])


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


__all__ = ["DEFAULT_CONTEXT", "DEFAULT_COUNT", "ReplySuggestionUseCase"]
