# src/application/use_cases/travel_preference.py
"""旅游链第一段：把「这个人的旧事 + 你发给 bot 的那句话」攒成材料，归纳成一份 brief。

**只到 brief 为止**：不排行程、不调地图、不算路线 —— 那些是 P4 的事，这一步只回答
"TA 可能想去哪、有什么偏好和限制、哪些没依据"。

两半，花钱的只有后一半：

    gather()  攒证据：RAG 语义捞旧事 + 按旅游词扫原话 + 你发来的那句话   —— 不花钱
    brief()   gather() → 模型归纳一次 → TravelBrief                      —— 一次调用

**证据从 RAG 捞**（用户 2026-10-22 定的）：向量库里装的是**事实**（一句话 + 属于谁 +
发生时间），按 `session_id` 收窄取相关的，不是把聊天原话按关键词硬筛 —— 试过，拿
旅游词 LIKE 事实表，"好玩"会把「觉得好玩」全捞进来，噪音比语义检索大得多。

**原话那一路还是留着的**：RAG 里只有"抽取器认为值得记"的事实，没被抽成事实的原话
（一句「明天到了我们先去酒店好不好」）就捞不到，所以照旧按旅游词扫一遍聊天。

**跟回复链的边界**（plan §3.1）：这里只共用 `VectorStore` / `EmbeddingProvider` 两个
底层端口，不 import 回复链的用例和 DTO；检索用的词表和问法列表是这一份自己的常量。
回复链那边"要回的那句话"跟这里"你发来的那句话"是两码事，别混。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import datetime, timedelta

from src.application.dtos.serialization import load_time

from src.application.dtos.travel_result import (
    SOURCE_FACT,
    SOURCE_MESSAGE,
    SOURCE_REQUEST,
    WHO_BOTH,
    WHO_CONTACT,
    WHO_USER,
    TravelBrief,
    TravelEvidence,
    TravelEvidenceSet,
)
from src.application.ports.embedding import EmbeddingError, EmbeddingProvider
from src.application.ports.travel_advisor import TravelAdvisor
from src.application.ports.vector_store import VectorStore, VectorStoreError
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.message_reader import read_tail
from src.domain.repositories.message_repo import MessageRepository
from src.domain.repositories.profile_repo import ProfileRepository

# 往前看多少天。**0 = 不限**（默认）：旅游话题本来就稀，默认卡窗口会悄悄丢证据。
DEFAULT_DAYS = 0
# 原话那一路往前读多少条（这个人的会话里）。这是"干活的量"，不是显示条数。
# **给得大是有原因的**：最多话的那个会话有 12,528 条（2026-04~10），原来写 2000
# 只够往回看十天 —— 旅游这种事一年聊两回，被砍掉的全是真正有用的那句。
SCAN_TAIL = 20000
# 没配嵌入时，事实那一路翻多少条（只按关键词，不调模型）
SCAN_FACTS = 500

# 每次问向量库取几条；几条问法合起来去重后，每个来路各留这么多条证据。
#
# **两个来路分开配额**（不是共用一个总上限）：一开始共用一个 60，结果按时间一排，
# 最近两天的一堆"不想去洗澡""出发"把四月那句"五一要么去杭州"直接挤出榜外 ——
# 旅游这种事一年聊两回，**用新的挤掉相关的是最亏的**。
TOP_K = 12
MAX_FACT_EVIDENCE = 25     # 旧事：按相关度留
MAX_MESSAGE_EVIDENCE = 25  # 原话：按时间留（原话那一路只能靠词筛，相关度算不出来）
# 一条证据里引用的原文最长留多少字（事实是摘要、原话可能很长）
MAX_EVIDENCE_CHARS = 200

# 相关度下限（余弦相似度）。**跟回复链的 0.60 不是同一个数，别照抄**：
# 拿「小林」（2,564 条事实）实测，同一批问法下 ——
#   0.60：只剩 1~2 条，真相关的那几条（"五一要么去杭州" 0.61、"对方提出想让我陪TA去杭州" 0.49、
#         "订了酒店 73 块" 0.46）大半被切掉；
#   0.55：留十来条，一半相关，酒店/假期那几条能进来；
#   0.50：留五十条，噪音过半（"我去洗澡了" 0.51）。
# 所以旅游取 0.55：**宁可多带几条让模型自己挑** —— 它被要求逐条指回原文，
# 挑不出来就得写进 unknown；反过来漏掉的那条，模型再怎么读也补不回来。
# **这批数是 text-embedding-v4 量的**；config.toml 现在跑的是
# qwen3.7-text-embedding-flash —— 换模型要重测。
TRAVEL_MATCH_SCORE = 0.55

# 扫聊天原话用的词。**跟路由那张旅游词表不是一回事**：路由那张判的是"这句话是不是
# 让我规划行程"（祈使句），这张判的是"这句聊到了出门玩"（陈述句），两边的词本来就
# 不该一样 —— 共用一张表会让两边都变差。
#
# **只留名词性的、指向明确的词**。动词和泛词（"出发""想去""放假""去玩"）全删了：
# 「出发」是出门买菜，「想去」会被「不想去洗澡」命中，一筛就是上百条噪音把真话埋掉。
TRAVEL_SCAN_WORDS: tuple[str, ...] = (
    "旅游", "旅行", "出去玩", "去哪玩", "酒店", "民宿", "机票", "门票",
    "景点", "海边", "爬山", "看海", "古镇", "行程",
    "寒假", "暑假", "假期", "五一", "十一", "国庆",
)

# 拿这些问法去向量库捞旧事。**写死、能一眼核对**：问法换来换去，捞出来的东西
# 就没法对比了；要加一条就在这里加，别在 prompt 里让模型现编。
#
# 措辞是实测挑的：写成一件事一句话（"订了酒店、住宿花了多少钱"）比写成
# 一串并列词（"想去哪个城市、哪个地方、哪片海"）捞得准 —— 事实库里存的就是
# "谁做了什么"这样的句子，问法离它越近，分越高。
TRAVEL_QUERIES: tuple[str, ...] = (
    "两个人商量去哪儿玩",
    "想去某个城市、某个地方",
    "订了酒店、住宿花了多少钱",
    "放假了怎么安排、出去玩几天",
    "出远门的顾虑：怕冷、怕累、没时间",
)


class TravelPreferenceUseCase:
    """攒材料 + 归纳。构造全 keyword-only，跟回复链那边一个写法。"""

    def __init__(
        self,
        *,
        query: ContactQueryUseCase,
        messages: MessageRepository,
        facts: ProfileRepository,
        advisor: TravelAdvisor,
        embedding: EmbeddingProvider | None = None,
        store: VectorStore | None = None,
        tail: int = SCAN_TAIL,
        top_k: int = TOP_K,
        max_facts: int = MAX_FACT_EVIDENCE,
        max_spoken: int = MAX_MESSAGE_EVIDENCE,
    ) -> None:
        self._query = query
        self._messages = messages
        self._facts = facts
        self._advisor = advisor
        # 嵌入这一格没配就是 None —— 那时候事实那一路退回关键词，**不假装有相关度**
        self._embedding = embedding
        self._store = store
        self._tail = tail
        self._top_k = top_k
        self._max_facts = max_facts
        self._max_spoken = max_spoken

    # ------------------------------------------------------------ 认人

    def resolve(self, name: str):
        """按称呼找会话。唯一命中才返回，撞车返回 None（跟回复链同一个规矩）。"""
        return self._query.resolve(name)

    def candidates(self, name: str):
        return self._query.match(name)

    # ------------------------------------------------------------ 攒证据

    def gather(
        self,
        name: str,
        *,
        session_id: str | None = None,
        request: str = "",
        days: int = DEFAULT_DAYS,
        now: datetime | None = None,
    ) -> TravelEvidenceSet:
        """攒这一次的材料。**不花钱**：只查库，不调模型（嵌入那一路会调嵌入接口）。"""
        started_at = now or datetime.now()
        request = (request or "").strip()
        asked_for = name
        warnings: list[str] = []

        session = None
        if session_id:
            # 已经知道是谁：只按 id 取一次（拿显示名/群聊标记），不再按名字扫。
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
                # 撞车和查无此人是两回事：撞车要你选，查无此人这条路就走不通 ——
                # brief 是"从 TA 的经历里读出来的"，没有经历可读就没什么可读。
                candidates = tuple(
                    item.session.display_name for item in resolution.candidates
                )
                if candidates:
                    return TravelEvidenceSet(
                        asked_for=asked_for, contact=name, request=request, days=days,
                        candidates=candidates,
                        warnings=("名字对上了不止一个会话，先用更完整的名字再试",),
                    )
                return TravelEvidenceSet(
                    asked_for=asked_for, contact=name, request=request, days=days,
                    blocked_reason=f"库里没有「{name}」这个人的记录 —— 这份 brief 是从 TA 的旧事里读出来的，没有旧事就没有依据",
                )

        is_group = bool(session.is_group) if session is not None else False
        if is_group:
            warnings.append("这是个群聊：下面的话不一定都是 TA 说的，看证据里的说话人")

        since = (
            started_at - timedelta(days=days) if days and days > 0 else None
        )

        items: list[TravelEvidence] = []
        items.extend(self._facts_evidence(session_id, since=since, warnings=warnings))
        scanned, spoken = self._message_evidence(session_id, since=since)
        items.extend(spoken)
        if request:
            # 你发给 bot 的那句话自带约束（几天、什么预算、什么时候），**一定带上** ——
            # 它不在任何聊天记录里，丢了就没人补得回来。
            items.append(
                TravelEvidence(
                    source=SOURCE_REQUEST, text=request, when=started_at, who=WHO_USER
                )
            )

        total = self._facts.count_facts(session_id)
        indexed = (
            self._store.count_session(session_id) if self._store is not None else 0
        )
        return TravelEvidenceSet(
            asked_for=asked_for,
            contact=name,
            session_id=session_id,
            known=True,
            request=request,
            days=days,
            items=tuple(self._merge(items)),
            facts_total=total,
            facts_indexed=indexed,
            scanned=scanned,
            retrieval=self._retrieval_label(),
            warnings=tuple(warnings),
        )

    def _retrieval_label(self) -> str:
        return "向量" if (self._embedding is not None and self._store is not None) else "关键词"

    # ---- 旧事（RAG 那一路）----

    def _facts_evidence(
        self, session_id: str, *, since: datetime | None, warnings: list[str]
    ) -> list[TravelEvidence]:
        if self._embedding is not None and self._store is not None:
            # **一个人一条事实都没有**：五条问法各嵌一次也是白花，直接空手
            if self._facts.count_facts(session_id) == 0:
                return []
            # 索引里还没有他的分区（灌库是手动的一步）→ 退回关键词，别假装
            # "检索没有相关旧事"——两条路的差别要让报告说得出来
            if self._store.count_session(session_id) == 0:
                warnings.append(
                    "记忆索引里还没有这个人的事实，这次退回按关键词找（不是没有旧事）"
                )
                return self._facts_by_words(session_id, since=since)
            try:
                return self._facts_by_meaning(session_id, since=since, warnings=warnings)
            except (EmbeddingError, VectorStoreError) as error:
                # 检索这一格坏了不该让整份 brief 起不来：退关键词并在报告里说清
                warnings.append(
                    f"按语义找旧事没成功（{error}）—— 这次退回按关键词找"
                )
                return self._facts_by_words(session_id, since=since)
        return self._facts_by_words(session_id, since=since)

    def _facts_by_meaning(
        self, session_id: str, *, since: datetime | None, warnings: list[str]
    ) -> list[TravelEvidence]:
        """按几条写死的问法，在这个人的分区里取相关的旧事。

        **索引可能比事实旧**（灌库是手动的一步）：捞出来的只是"索引里有的那些"，
        差多少条要说出来 —— 不说的话，"索引里没有"会被当成"没发生过"。
        """
        alive = self._facts.existing_fact_ids(session_id)
        found: dict[str, TravelEvidence] = {}
        for question in TRAVEL_QUERIES:
            vector = self._embedding.embed_one(question)
            for hit in self._store.search(
                vector, k=self._top_k, filters={"session_id": session_id}
            ):
                if hit.score < TRAVEL_MATCH_SCORE:
                    continue
                payload = hit.payload or {}
                statement = str(payload.get("statement") or "").strip()
                fact_id = str(payload.get("fact_id") or hit.key)
                # 幽灵条目：索引还在，事实已经删了。**别把已经不在了的事当记忆说出来。**
                if not statement or fact_id not in alive:
                    continue
                when = load_time(payload.get("observed_at"))
                if since is not None and when is not None and when < since:
                    continue
                previous = found.get(fact_id)
                if previous is not None and previous.score is not None and previous.score >= hit.score:
                    continue
                found[fact_id] = TravelEvidence(
                    source=SOURCE_FACT,
                    text=statement,
                    when=when,
                    who=_who_of_subject(payload.get("subject")),
                    ref=fact_id,
                    score=float(hit.score),
                )
        return list(found.values())

    def _facts_by_words(
        self, session_id: str, *, since: datetime | None
    ) -> list[TravelEvidence]:
        """没配嵌入时的退化路：按旅游词在事实里找，**不假装有相关度**（score 是 None）。"""
        facts = self._facts.list_facts(session_id, limit=SCAN_FACTS, newest_first=True)
        found: list[TravelEvidence] = []
        for fact in facts:
            if since is not None and fact.observed_at < since:
                continue
            if not _hits_words(fact.statement):
                continue
            found.append(
                TravelEvidence(
                    source=SOURCE_FACT,
                    text=fact.statement,
                    when=fact.observed_at,
                    who=_who_of_subject(fact.subject.value),
                    ref=fact.fact_id,
                )
            )
        return found

    # ---- 原话（扫聊天那一路）----

    def _message_evidence(
        self, session_id: str, *, since: datetime | None
    ) -> tuple[int, list[TravelEvidence]]:
        """读末尾 `tail` 条，按旅游词筛。**光靠读是不够的** —— 返回读了多少条，
        让人知道"没找到"是因为真没有，还是因为读得太少。"""
        messages = read_tail(self._messages, session_id, self._tail)
        found: list[TravelEvidence] = []
        for message in messages:
            if since is not None and message.timestamp < since:
                continue
            if not _hits_words(message.content):
                continue
            found.append(
                TravelEvidence(
                    source=SOURCE_MESSAGE,
                    text=_clip(message.content),
                    when=message.timestamp,
                    who=_who_of_role(message.sender_role.value),
                    ref=message.message_id,
                )
            )
        return len(messages), found

    # ---- 合并 ----

    def _merge(self, items: Sequence[TravelEvidence]) -> list[TravelEvidence]:
        """去重、分桶、各自截断。

        **同一句话可能既被抽成事实、又躺在聊天里** —— 按文本去重，留先来的那条
        （事实那条带相关度分数，信息更多）。

        摆的顺序就是 prompt 里看到的顺序：先说旧事（按相关度），再说原话（按时间），
        你发来的那句话在最前面（它是这次要问的东西，不是背景）。
        """
        seen: set[str] = set()
        unique: list[TravelEvidence] = []
        for item in items:
            key = _fingerprint(item.text)
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)

        requests = [i for i in unique if i.source == SOURCE_REQUEST]
        facts = [i for i in unique if i.source == SOURCE_FACT]
        spoken = [i for i in unique if i.source == SOURCE_MESSAGE]
        # 旧事按相关度（分数越高越前），没分数的排最后
        facts.sort(key=lambda i: i.score if i.score is not None else 0.0, reverse=True)
        # 原话按时间，新的在前；**没有日期的排最后**（排最前会把它顶成"最新的事"）
        spoken.sort(key=lambda i: i.when.timestamp() if i.when else 0.0, reverse=True)
        return (
            requests
            + facts[: self._max_facts]
            + spoken[: self._max_spoken]
        )

    # ------------------------------------------------------------ 归纳

    def brief(
        self,
        name: str,
        *,
        session_id: str | None = None,
        request: str = "",
        days: int = DEFAULT_DAYS,
        now: datetime | None = None,
    ) -> TravelBrief:
        """攒材料 + 让模型归纳一次。**走不通就不花这次调用**（材料空/名字撞车）。"""
        evidence = self.gather(
            name, session_id=session_id, request=request, days=days, now=now
        )
        if not evidence.ready:
            return TravelBrief(evidence=evidence, warnings=evidence.warnings)
        if not evidence.contact_items and not evidence.request:
            return TravelBrief(
                evidence=evidence,
                unknown=("这次没捞到任何跟出门玩有关的旧事",),
                warnings=("一句相关的话都没捞到 —— 别硬写，先看一眼 `--evidence-only` 捞到了什么",),
            )

        started = time.monotonic()
        draft = self._advisor.read(evidence)
        return TravelBrief(
            evidence=evidence,
            destinations=draft.destinations,
            preferences=draft.preferences,
            constraints=draft.constraints,
            unknown=draft.unknown,
            failed=draft.failed,
            model=draft.model or self._advisor.model,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            warnings=tuple(evidence.warnings) + tuple(draft.warnings),
        )


# ---------------------------------------------------------------- 小工具


def _who_of_subject(subject: object) -> str:
    """事实的 subject → 证据的 who。`relation`（我们俩的关系）算"共同"。"""
    text = str(subject or "").strip().lower()
    if text == "user":
        return WHO_USER
    if text == "relation":
        return WHO_BOTH
    return WHO_CONTACT


def _who_of_role(role: object) -> str:
    """消息的 sender_role → 证据的 who。群成员算 TA 那边（说话人写在哪条证据里）。"""
    text = str(role or "").strip().lower()
    if text == "user":
        return WHO_USER
    return WHO_CONTACT


def _hits_words(text: str) -> bool:
    return any(word in text for word in TRAVEL_SCAN_WORDS)


def _clip(text: str) -> str:
    """一条证据留多长。**只截长的那几条**：一条语音转写能有好几百字，全带上
    会把别的证据挤出 prompt，而它多半只有一句有用。"""
    text = " ".join((text or "").split())
    if len(text) <= MAX_EVIDENCE_CHARS:
        return text
    return text[: MAX_EVIDENCE_CHARS - 1] + "…"


def _fingerprint(text: str) -> str:
    """去重用的指纹：去掉空白和标点后的小写文本。"""
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


__all__ = [
    "DEFAULT_DAYS",
    "MAX_EVIDENCE_CHARS",
    "MAX_FACT_EVIDENCE",
    "MAX_MESSAGE_EVIDENCE",
    "SCAN_FACTS",
    "SCAN_TAIL",
    "TOP_K",
    "TRAVEL_MATCH_SCORE",
    "TRAVEL_QUERIES",
    "TRAVEL_SCAN_WORDS",
    "TravelPreferenceUseCase",
]
