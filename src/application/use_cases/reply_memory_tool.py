# src/application/use_cases/reply_memory_tool.py
"""`search_memory` —— 让模型自己决定"要不要再翻一下这个人的旧事"。

材料里已经有一段**固定记忆**（`prepare()` 按要回的话检索出来的）。这个工具补的是
另一种情况：模型看完材料觉得某件事对不上、或者想确认一个细节，可以自己换个说法再查。
**不是每句话都该查** —— 查不查由模型看着办，最多两轮（上限在 advisor 里）。

它只做两件事（2026-10-23 收敛，用户原话："searchmemory 不是只用来取 rag 吗"）：

1. **RAG 检索旧事**（按相关度；没配嵌入就退回事实表的关键词匹配）；
2. **每条旧事挂上它自己的聊天原文** —— 抽取这条结论时记下了"是从哪几条消息读出来的"
   （`evidence_of`），按 id 取回来，最多 3 条，挂在同一条旧事下面。

**不再满库扫关键词**：以前那条"翻聊天库"的线是按词 LIKE 全库撞（`讨厌什么` 会撞出
`你懂什么` / `什么玩意` 这种），捞回来一堆废话，还把真正有出处的原文挤掉。原文本来就
有出处，不该靠撞。

边界写死在这一个类里：

- **只查当前 `session_id`**，跨人绝不通；
- 评测回放（`before` 有值）时只翻那个时刻之前的事，不碰向量库（那里是今天的事实）；
- 没配嵌入就退化到关键词匹配，**不假装有相关度**（`score` 是 null）；
- 跟固定记忆块、以及本次已经查过的条目**去重**，一条都不重复塞给模型；
- 原文挑不出来就**不带**（语音/图片那种事实本来没有文字原文），不硬凑。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from datetime import datetime

from src.application.dtos.serialization import dump_json

from src.application.ports.embedding import EmbeddingError
from src.application.ports.vector_store import VectorStoreError
from src.application.use_cases.contact_query import ContactQueryUseCase
from src.application.use_cases.memory_recall import MemoryRecallUseCase
from src.domain.entities.chat_message import ChatMessage, SenderRole
from src.domain.services.memory import MAX_QUOTES, MemoryItem
from src.domain.services.text_search import query_terms, score_text

TOOL_NAME = "search_memory"
DEFAULT_K = 8
MAX_K = 20
MAX_RETURNED = 20
# 每条记录自己带的来源标记 —— **这个值会原样进 prompt**：用户看 prompt 时要一眼能
# 认出"这条是 RAG 检索回来的"（2026-10-23 从 `fact` 改成 `rag`）。
SOURCE_RAG = "rag"       # 从 RAG 记忆库（事实向量库）检索出来的旧事
_SPACES = re.compile(r"\s+")
# 光秃秃的占位符（[图片] / [语音] / [文件]）—— 把方括号那几段去掉就没内容了
_PLACEHOLDER = re.compile(r"[\[［(（【][^\]］)）】]*[\]］)）】]")

SPEC = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "在当前这个联系人的过往记录里按话题查细节（答应过的事、计划、身体安排、"
            "某次提到的人或地点）。回来的每条是**从 RAG 记忆库检索出来的旧事**，"
            "标着 `source`（`rag`）、`said_at`（这句话是什么时候说的）和 `score`。"
            "**有的旧事下面还带 `quotes`** —— 那是这条结论**对应的聊天原文**"
            "（抽取时记下的出处，不是按词猜的），要引用就用它，它比结论硬。"
            "材料里已经有最近的记忆；只有当你需要确认某件事、或者想找更早的记录时才调用。"
            "不要为了凑材料反复查。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "要找的事，写成一句短话（比如「她说要去复查」）",
                },
                "k": {
                    "type": "integer",
                    "description": f"最多回几条，1~{MAX_K}",
                    "minimum": 1,
                    "maximum": MAX_K,
                },
            },
            "required": ["query"],
        },
    },
}


class SearchMemoryTool:
    """一次回复 run 一个实例 —— 去重集合跟着 run 走。"""

    def __init__(
        self,
        *,
        session_id: str,
        query: ContactQueryUseCase,
        recall: MemoryRecallUseCase | None,
        before: datetime | None = None,
        exclude: Sequence[MemoryItem] = (),
        limit: int = MAX_RETURNED,
    ) -> None:
        self._session_id = session_id
        self._query = query
        self._recall = recall
        self._before = before
        self._limit = limit
        self._seen = {_key(item.statement) for item in exclude if item.statement.strip()}
        self.returned = 0

    @property
    def spec(self) -> dict:
        return SPEC

    def run(self, arguments: dict[str, object]) -> str:
        started = time.monotonic()
        query = str(arguments.get("query") or "").strip()
        k = _clip_k(arguments.get("k"))
        if not query:
            return dump_json({"items": [], "note": "query 是空的，什么都没查"})

        try:
            items, mode, note = self._facts(query, k)
        except (EmbeddingError, VectorStoreError) as error:
            # 向量那条线挂了不把整条链打断：退回事实表的关键词匹配（不假装有相关度）
            found, scanned = self._query.search_facts(
                self._session_id, query, k=k, before=self._before
            )
            items = list(found)
            mode = "keyword"
            note = f"向量检索失败（{error}），退回关键词匹配；翻了 {scanned} 条"

        merged = [_fact_item(item) for item in items]
        fresh = self._fresh(merged, k)
        self.returned += len(fresh)
        # **"找到几条"和"带回几条"分开说**：找到 10 条、按 k 只带 3 条，不说清楚
        # 就会以为另外 7 条不存在（2026-10-22 实测踩过）。
        dropped = len(merged) - len(fresh)
        if dropped > 0:
            note += f"；另有 {dropped} 条按 k 截掉了（要更多就把 k 调大）"
        # **每条旧事挂上它自己的聊天原文**（有出处的那几条）。`db` 数的是原文条数：
        # 后台那一行要能看出"这次带回来几条旧事、其中几条附上了原文"。
        quotes = self._attach_quotes(fresh)
        result: dict[str, object] = {
            "items": fresh,
            "counts": {"rag": len(fresh), "db": quotes},
            "mode": mode,
            "note": note if fresh else f"{note}；没有找到可用的记录",
        }
        return dump_json(result)

    def _facts(self, query: str, k: int) -> tuple[list[MemoryItem], str, str]:
        """RAG 那条线：评测回放只翻那一刻之前；配了嵌入按相关度，没配按关键词。"""
        if self._before is not None:
            items, scanned = self._query.search_facts(
                self._session_id, query, k=k, before=self._before
            )
            return (
                list(items),
                "replay",
                f"评测回放：只翻这条消息之前的记录，翻了 {scanned} 条",
            )
        if self._recall is None:
            items, scanned = self._query.search_facts(self._session_id, query, k=k)
            return (
                list(items),
                "keyword",
                f"没配嵌入，按关键词匹配（不是相关度），翻了 {scanned} 条",
            )
        selection = self._recall.recall(self._session_id, query, k=k)
        note = f"按相关度查了这个人的 {selection.total} 条旧事"
        if selection.stale:
            note += "；索引和事实对不上，可能不全"
        return list(selection.items), "recall", note

    def _attach_quotes(self, facts: list[dict[str, object]]) -> int:
        """给每条旧事挂上**它自己的聊天原文**，返回挂上去的总条数。

        **按 id 取，不按词搜**（`evidence_of`）。两种情况分开处理：

        - 抽取时**指名了**（`picked`）：那几条就是这几条，**全拿，一条不砍** ——
          不用再猜哪条更像，模型已经指过了；
        - 只有一整批 `evidence_ids`（老事实）：那批是整段对话（几十条），
          所以按这条结论的话挑出最像的最多 `MAX_QUOTES` 条。

        两种都挑不出来就不挂（语音/图片那条事实本来没有文字原文）。
        """
        fact_ids = [str(fact.get("fact_id") or "") for fact in facts]
        evidence = self._query.evidence_of(fact_ids)
        if not evidence:
            return 0
        wanted = sorted({mid for row in evidence.values() for mid in row.message_ids})
        by_id = {message.message_id: message for message in self._query.messages_by_ids(wanted)}
        total = 0
        for fact in facts:
            row = evidence.get(str(fact.get("fact_id") or ""))
            if row is None:
                continue
            found = [by_id[mid] for mid in row.message_ids if mid in by_id]
            picks = (
                _quotes_of(found, before=self._before)
                if row.picked
                else _pick_quotes(found, str(fact.get("statement") or ""), before=self._before)
            )
            if picks:
                fact["quotes"] = picks
                total += len(picks)
        return total

    def _fresh(self, items: Sequence[dict[str, object]], k: int) -> list[dict[str, object]]:
        """去重 + 封顶：跟固定记忆块、以及本次已经查过的条目都不重复。"""
        budget = max(self._limit - self.returned, 0)      # 一轮 run 的总上限
        room = min(k, budget)
        if room <= 0:
            return []
        kept: list[dict[str, object]] = []
        for item in items:
            key = _key(_text_of(item))
            if not key or key in self._seen:
                continue
            self._seen.add(key)
            kept.append(item)
            if len(kept) >= room:
                break
        return kept

    def digest(self, payload: str) -> str:
        """**进上下文的那份摘要**：一条一行，日期 + 结论 + 原文。

        原文要带上 —— 结论是抽取器写的，真正硬的是当时说的那几句（见模块头）。
        原始返回（含 `fact_id` / `score`）留在工作记忆里，不往上下文里塞。
        """
        try:
            data = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return ""
        if not isinstance(data, dict):
            return ""
        if data.get("error"):
            return f'错误：{data["error"]}'
        items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
        if not items:
            return str(data.get("note") or "没找到")
        lines = []
        for item in items:
            said = str(item.get("said_at") or "")[:10]
            head = f'- {said} [{item.get("source")}] {item.get("statement")}'.strip()
            quotes = [q for q in (item.get("quotes") or []) if isinstance(q, dict)]
            if quotes:
                head += "｜原文：" + " / ".join(str(q.get("text") or "") for q in quotes[:2])
            lines.append(head)
        return "\n".join(lines)


def _clip_k(value: object) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_K
    return max(1, min(number, MAX_K))


def _key(statement: str) -> str:
    return _SPACES.sub("", statement or "").casefold()


def _fact_item(item: MemoryItem) -> dict[str, object]:
    """一条**旧事**（从 RAG 记忆库检索出来的结论）。"""
    detail: dict[str, object] = {
        "source": SOURCE_RAG,
        # fact_id 留着：这条结论是库里哪一条，出事（结论抽歪了）能一条 SQL 回查
        "fact_id": item.fact_id,
        "statement": item.statement,
    }
    if item.observed_at is not None:
        # **字段名要说清楚它是什么**（2026-10-22 从 `when` 改过来）：这是"这句话
        # 是什么时候说的"，**不是事情本身发生/约定的时间**。叫 `when` 的时候，
        # 模型和人都容易把 10-15 当成"检查定在 10-15"，然后答出一句不存在的话。
        detail["said_at"] = item.observed_at.isoformat()
    # 没算过分就真的是 null —— 别把关键词匹配写成 0.0 相关度
    detail["score"] = round(item.score, 3) if item.score is not None else None
    return detail


def _pick_quotes(
    messages: Sequence[ChatMessage],
    statement: str,
    *,
    before: datetime | None = None,
) -> list[dict[str, object]]:
    """在这批消息里挑出**最像这条结论的出处**的那几条（最多 `MAX_QUOTES`）。

    挑法就是这条结论那句话切出来的词（长词优先，跟事实检索同一个口径）——
    候选只有"抽这条事实时读过的那些消息"（几十条），所以"撞词"在这里是有意义的：
    `我抱怨这周加了两节课，并说"我讨厌四月"` 会在那批里撞到 `我讨厌四月`。
    （满库 1 万多条上这么撞才会撞出废话 —— 那是另一回事，那条线已经删了。）

    挑不出来就返回空：**不硬凑**（语音/图片那条事实本来没有文字原文）。
    回放（`before`）时，那一刻之后的消息一条都不许出现。

    **这里不砍词表**：候选只有几十条，多比几个词不花钱；而"结论那句话里的长词"常常
    在原文里换个说法，真正对得上的是短词（`对方说自己爱吃卤菜` 对上
    `我给你点了卤菜`，靠的就是「卤菜」两个字）。砍了就只能碰运气。
    """
    terms = query_terms(statement)
    if not terms:
        return []
    scored: list[tuple[int, ChatMessage]] = []
    for message in messages:
        text = (message.content or "").strip()
        if not _usable(text):
            continue
        if before is not None and message.timestamp >= before:
            continue
        score = score_text(text, terms)
        if score:
            scored.append((score, message))
    if not scored:
        return []
    # 命中的词越长、越多越像出处；同分新的在前。
    scored.sort(key=lambda pair: (pair[0], pair[1].timestamp), reverse=True)
    # **只留"跟最像的那条差不到一半"的**（严格过半）：同一批里总有几条只是碰巧带个
    # 两字词（`讨厌这个` 旁边站着 `这个还是没做`）—— 那不算出处。挑不出来就不挂。
    best = scored[0][0]
    scored = [pair for pair in scored if pair[0] * 2 > best]
    # 最后**按时间正序摆出来**，读着顺。
    picked = sorted((message for _score, message in scored[:MAX_QUOTES]),
                    key=lambda message: message.timestamp)
    return [_quote_of(message) for message in picked]


def _quotes_of(
    messages: Sequence[ChatMessage], *, before: datetime | None = None
) -> list[dict[str, object]]:
    """**抽取时指名的那几条，全拿** —— 一条不砍（2026-10-23，你说的）。

    跟 `_pick_quotes` 的区别：那个是"没说哪几条、只能在一整段里猜"，
    所以得挑；这里模型已经指过名了，再挑就等于不信它指的那几条。
    只滤掉两样：占位符（`[图片]` 这种没内容可引）和回放时越界的。
    """
    kept = [
        message
        for message in messages
        if _usable((message.content or "").strip())
        and not (before is not None and message.timestamp >= before)
    ]
    kept.sort(key=lambda message: message.timestamp)
    return [_quote_of(message) for message in kept]


def _quote_of(message: ChatMessage) -> dict[str, object]:
    return {
        "text": (message.content or "").strip(),
        "who": "我" if message.sender_role is SenderRole.USER else "TA",
        "said_at": message.timestamp.isoformat(),
    }


def _usable(text: str) -> bool:
    """这条能当原文用吗 —— 光秃秃的占位符（`[图片]` / `[语音]` / `[文件]`）不算。"""
    return len(_PLACEHOLDER.sub("", text).strip()) >= 2


def _text_of(item: dict[str, object]) -> str:
    return str(item.get("statement") or item.get("text") or "")


__all__ = [
    "MAX_K", "MAX_RETURNED", "MAX_QUOTES", "SPEC", "SOURCE_RAG", "TOOL_NAME",
    "SearchMemoryTool",
]
