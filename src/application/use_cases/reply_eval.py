# src/application/use_cases/reply_eval.py
"""第三条线：拿**已知答案**的对话，量"猜下一句"准不准。

做法（这就是评测的全部秘密）：从真实记录里挖出「对方连着说了几句 → 我回了什么」，
把**我的那句藏起来**，其余照旧喂给现在这条回复链，再让人判"猜得跟真的像不像"。

四件容易做错、所以写死在代码里的事：

1. **答案是按 message_id 切掉的，不是按时间。** 源数据只有秒级精度，同一秒里
   谁先谁后分不出来；按时间切，要么把答案漏进上下文（评测虚高、还查不出来），
   要么把对方那句话也切掉。切不掉就**作废这条样本**，绝不"照现在算"。
2. **画像 / 我的画像 / 记忆也只能看到答案之前的东西。** 它们都是后来才抽的，
   取最新版照样把答案之后发生的事漏回来（见 `prepare` 的 `before_message_id`）。
   那时还没有画像就当作没有 —— 不退到最新版；记忆按时间取、不走向量检索。
3. **只有已闭合的片段能当样本**（跟画像那边同一个切法）。尾巴还在等人接话，
   拿它当样本，等于考一道还没出完的题。
4. **裁判失败 ≠ 猜错。** 没评上分（模型答歪、调用失败）记 None，不进命中率的分母 ——
   不然一次网络抖动就能让分数掉一截，而且看不出是抖的。

**它量的是"猜得准不准"，不是"回得好不好"**：真实回复是标准答案，所以"像我平时
那样回"才算命中。好不好得你自己看（报告里候选和真实回复并排摆着）。
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from src.application.dtos.reply_eval_result import EvalReport, EvalSample
from src.application.dtos.reply_survey_result import SurveyReport, SurveyRow
from src.application.ports.reply_judge import ReplyJudge
from src.application.use_cases.contact_query import SESSION_SCAN, ContactQueryUseCase
from src.application.use_cases.reply_suggestion import (
    DEFAULT_CONTEXT,
    DEFAULT_COUNT,
    ReplySuggestionUseCase,
)
from src.domain.entities.chat_message import ChatMessage
from src.domain.entities.chat_session import ChatSession
from src.domain.services.conversation_chunker import (
    select_dyads,
    split_episodes,
)

DEFAULT_SAMPLES = 20
DEFAULT_HISTORY = 2000        # 从最近这么多条消息里挖样本
MIN_ACTUAL_CHARS = 2          # 真实回复太短（"嗯"/"哦"）当不了标准答案
DEFAULT_SEED = 0              # 固定种子：同一段历史跑两次，抽样必须一样

# 看不到内容的消息：`[图片]` / `[语音]` 这类，当不了标准答案（我们也不知道他"说了"什么）
OPAQUE_PREFIX = "["

# 一段对话挖不出样本的三类原因。**分类留着**（不是一串没法统计的流水）：
# "为什么题只有这么点"要答得上来，而这三类的对策完全不同 —— 没回是对方的事、
# 答案是占位符是转写的事、空的没得说。
SKIP_NO_REPLY = "对方说了我没回"
SKIP_BAD_ANSWER = "我的回复当不了答案"
SKIP_EMPTY_STIMULUS = "对方那句话是空的"


@dataclass(frozen=True)
class _Seed:
    """抽到的一条样本，还没花钱跑模型。"""

    session_id: str
    contact: str
    stimulus: str
    actual: str
    when: datetime
    answer_message_id: str    # 拿它当"到此为止"的界碑
    blind: bool = False       # 对方那几句一条都看不到内容（语音/图片）


@dataclass(frozen=True)
class _Skip:
    """一段挖不出样本的对话。`kind` 是上面那三类之一（统计用），`detail` 是这一类
    各自还要说的话（比如我的那句回复长什么样）。"""

    kind: str
    at: datetime              # 那一段的开始时间
    detail: str = ""

    @property
    def text(self) -> str:
        """给人看的一行（报告里"没抽成样本的 N 处"就是它）。"""
        tail = f"（{self.detail}）" if self.detail else ""
        return f"{self.at:%m-%d %H:%M} {self.kind}{tail}"


class ReplyEvalUseCase:
    def __init__(
        self,
        *,
        query: ContactQueryUseCase,
        suggestion: ReplySuggestionUseCase,
        judge: ReplyJudge,
        history: int = DEFAULT_HISTORY,
        gap_minutes: int = 30,
        min_chars: int = 8,
        now: datetime | None = None,
    ) -> None:
        self._query = query
        self._suggestion = suggestion
        self._judge = judge
        self._history = history
        self._gap_minutes = gap_minutes
        self._min_chars = min_chars
        self._now = now

    @property
    def history(self) -> int:
        """从最近多少条消息里挖样本（命令行那个 --history 得真的落到这里）。"""
        return self._history

    # ------------------------------------------------------------ 抽样本（不花钱）

    def draw(
        self, name: str, *, samples: int = DEFAULT_SAMPLES, seed: int = DEFAULT_SEED
    ) -> tuple[list[_Seed], list[str], str]:
        """抽样本。返回（样本、被跳过的说明、认人失败时的原因）。

        `samples<=0` 表示全都要（跟别处 `limit<=0` 一个意思）。
        认人失败（名字撞车/查无此人）时第一个返回空、第三个返回原因 —— 由调用方
        决定是报错退出还是列候选让人选。
        """
        resolution = self._suggestion.lookup(name)
        match = resolution.match
        if match is None:
            near = [m.session.display_name for m in resolution.candidates]
            reason = (
                f"「{name}」匹配到多个会话：{'、'.join(near)} —— 换个更完整的称呼"
                if near
                else f"本地没有「{name}」这个人（先同步一次，或者换个称呼）"
            )
            return [], [], reason

        session = match.session
        messages = self._query.recent_context(session.session_id, self._history)
        seeds, skips = self._mine(session, messages)

        if samples > 0 and len(seeds) > samples:
            # 均匀抽，不取"最近 N 条"：最近的那批聊得多半是同一件事，样本会互相像
            picked = random.Random(seed).sample(seeds, samples)
            picked.sort(key=lambda s: s.when)
            seeds = picked
        return seeds, [s.text for s in skips], ""

    # ------------------------------------------------------------ 数题面（不花钱）

    def survey(
        self,
        *,
        limit: int = SESSION_SCAN,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> SurveyReport:
        """把每个聊天能出多少题数一遍 —— **一条模型都没调，不花钱**。

        跑真基线之前先看这个：只有三道题的人跑 20 条没有意义；题面全是语音的，
        跑出来的分不能当真（见 `EvalSample.blind`）；群聊的题**跑不通**
        （回复链按规矩挡群聊，见 `domain/services/analysis_scope.py`）。

        抽样的口径跟 `draw` 共用一份（`_mine`）—— "什么算一道题"只能有一个答案，
        普查数出来的和真跑时抽到的，必须是同一件东西。
        """
        sessions = self._query.sessions(limit=limit)
        rows: list[SurveyRow] = []
        empty = 0
        for index, session in enumerate(sessions, start=1):
            messages = self._query.recent_context(session.session_id, self._history)
            if progress is not None:
                progress(index, len(sessions), session.display_name or session.session_id)
            if not messages:
                # 会话在库里、消息一条没有：可能是同步只拉了会话头。**不算进题面**，
                # 但要数出来 —— 不数的话，"扫了 18 个聊天"跟"底下只有 12 行"对不上。
                empty += 1
                continue
            seeds, skips = self._mine(session, messages)
            rows.append(
                SurveyRow(
                    session_id=session.session_id,
                    contact=session.display_name or session.session_id,
                    is_group=session.is_group,
                    messages=self._query.message_count(session.session_id),
                    questions=len(seeds),
                    blind=sum(1 for s in seeds if s.blind),
                    skips=_count_kinds(skips),
                    last_at=session.last_message_time,
                )
            )
        # 题多的排前面，题一样多就按聊天量。**排序定死在这里**：视图只管排字，
        # 换个顺序看就换一套结论的话，报告就没法对着看了。
        rows.sort(key=lambda r: (-r.questions, -r.messages, r.contact))
        return SurveyReport(
            rows=tuple(rows), scanned=len(sessions), empty=empty, history=self._history
        )

    def _mine(
        self, session: ChatSession, messages: Sequence[ChatMessage]
    ) -> tuple[list[_Seed], list[_Skip]]:
        """从一段消息里挖样本 —— **抽样口径就这么一处**。

        `draw`（认了一个人再挖）和 `survey`（把所有人都挖一遍）都走这里：分开写
        两遍的话，"什么算一道题"迟早会分叉，而普查存在的意义就是它数出来的东西
        跟真跑的是一致的。
        """
        episodes, _tail = split_episodes(
            messages,
            session_id=session.session_id,
            is_group=session.is_group,
            gap_minutes=self._gap_minutes,
            min_chars=self._min_chars,
            now=self._now or datetime.now(),
        )

        seeds: list[_Seed] = []
        skips: list[_Skip] = []
        for episode in episodes:
            for their, mine in select_dyads(episode):
                if not their or not mine:
                    # 对方说了我没回 —— 没有"我当初怎么回的"可比，跳过（跟建索引一个口径）
                    skips.append(_Skip(kind=SKIP_NO_REPLY, at=episode.start))
                    continue
                stimulus = _join_round(their)
                actual = _join_round(mine)
                if len(actual.strip()) < MIN_ACTUAL_CHARS or _opaque(actual):
                    skips.append(_Skip(kind=SKIP_BAD_ANSWER, at=episode.start, detail=actual[:12]))
                    continue
                if not stimulus.strip():
                    skips.append(_Skip(kind=SKIP_EMPTY_STIMULUS, at=episode.start))
                    continue
                seeds.append(
                    _Seed(
                        session_id=session.session_id,
                        contact=session.display_name,
                        stimulus=stimulus,
                        actual=actual,
                        when=their[0].timestamp,
                        answer_message_id=mine[0].message_id,
                        blind=all(_opaque(m.content) for m in their),
                    )
                )
        return seeds, skips

    # ------------------------------------------------------------ 跑一轮

    def run(
        self,
        name: str,
        *,
        samples: int = DEFAULT_SAMPLES,
        count: int = DEFAULT_COUNT,
        seed: int = DEFAULT_SEED,
        context: int = DEFAULT_CONTEXT,
        progress: Callable[[str], None] | None = None,
        dry_run: bool = False,
    ) -> EvalReport:
        """抽样本 → 逐个跑回复链 → 交裁判打分。

        `dry_run=True` 时只抽样、一条模型都不调 —— 先看看抽到的是些什么题。
        """
        started = time.monotonic()
        seeds, skipped, reason = self.draw(name, samples=samples, seed=seed)
        if reason:
            return EvalReport(contact=name, session_id="", blocked_reason=reason, skipped=tuple(skipped))

        session_id = seeds[0].session_id if seeds else ""
        contact = seeds[0].contact if seeds else name
        if dry_run:
            # 抽样本身是要花钱之前最该看的一步：抽到的是什么题、答案是啥
            # （报告里 dry_run 一标，界面就知道这些样本没有候选、不用当成"没跑成"）
            return EvalReport(
                contact=contact, session_id=session_id, skipped=tuple(skipped),
                samples=tuple(
                    EvalSample(
                        session_id=s.session_id, contact=s.contact, stimulus=s.stimulus,
                        actual=s.actual, when=s.when, blind=s.blind,
                    )
                    for s in seeds
                ),
                advisor_model=self._suggestion.model, judge_model=self._judge.model,
                elapsed_ms=_elapsed_ms(started), dry_run=True,
            )

        results: list[EvalSample] = []
        for index, item in enumerate(seeds, start=1):
            sample = self._run_one(item, count=count, context=context)
            results.append(sample)
            if progress is not None:
                progress(_progress_line(index, len(seeds), sample))

        return EvalReport(
            contact=contact,
            session_id=session_id,
            samples=tuple(results),
            skipped=tuple(skipped),
            advisor_model=self._suggestion.model,
            judge_model=self._judge.model,
            elapsed_ms=_elapsed_ms(started),
        )

    def _run_one(self, item: _Seed, *, count: int, context: int) -> EvalSample:
        brief = self._suggestion.prepare(
            session_id=item.session_id,
            said=item.stimulus,
            context=context,
            before_message_id=item.answer_message_id,   # ★ 答案从这里往后，材料一概看不到
        )
        start = time.monotonic()
        advice = self._suggestion.advise(brief, count=count)
        candidates = tuple(s.text for s in advice.suggestions)

        base = dict(
            session_id=item.session_id,
            contact=item.contact,
            stimulus=item.stimulus,
            actual=item.actual,
            when=item.when,
            candidates=candidates,
            refusal=advice.refusal,
            blind=item.blind,
        )
        if not candidates:
            if advice.refusal:
                # 没给候选也可能是有意的结果（这个说法不能这么发，模型只说明了原因），
                # 所以不记成"没跑成"。但这条评测量的是猜不猜得中，它这一轮确实没猜
                # 到 —— 摆出来给人看，只是不进命中率的分母。
                return EvalSample(**base, elapsed_ms=_elapsed_ms(start))
            # 其余的空手而归（被挡住 / 模型一个字都没写）才算没跑成，原因照抄
            reason = "；".join(advice.warnings) or "模型一条候选都没给"
            return EvalSample(**base, error=reason, elapsed_ms=_elapsed_ms(start))

        judgement = self._judge.judge(
            stimulus=item.stimulus, actual=item.actual, candidates=candidates
        )
        return EvalSample(
            **base,
            score=judgement.score,
            best=judgement.best,
            why=judgement.why,
            error=judgement.error or ("" if judgement.ok else "裁判没给分"),
            elapsed_ms=_elapsed_ms(start),
        )


# ---------------------------------------------------------------- 内部

def _opaque(text: str) -> bool:
    """这条消息在我们这儿看不到内容（`[语音]` / `[图片]` / `[链接]` 这类占位符）。"""
    return text.strip().startswith(OPAQUE_PREFIX)


def _join_round(messages: Sequence[ChatMessage], limit: int = 6) -> str:
    """把连续几条合成一段 —— 单位是"一轮"，不是一句话。

    跟 `reply_retrieval._join` 是同一套拼法，**必须保持一致**：那边存的
    "什么话 → 我怎么回"和这边拿来当答案的东西，得是同一个东西。
    """
    parts = [m.content.strip() for m in messages if (m.content or "").strip()]
    return " / ".join(parts[-limit:])


def _count_kinds(skips: Sequence[_Skip]) -> tuple[tuple[str, int], ...]:
    """挖废的原因各几处，多的排前面。只列出现过的 —— 补一堆 0 出来没人看。"""
    counts: dict[str, int] = {}
    for item in skips:
        counts[item.kind] = counts.get(item.kind, 0) + 1
    return tuple(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))


def _progress_line(index: int, total: int, sample: EvalSample) -> str:
    if sample.error and not sample.candidates:
        return f"[{index}/{total}] {sample.when:%m-%d %H:%M} 没跑成：{sample.error[:40]}"
    return (
        f"[{index}/{total}] {sample.when:%m-%d %H:%M} "
        f"候选 {len(sample.candidates)} 条，裁判 {sample.score if sample.scored else '没给分'}"
        f"（{sample.verdict or '—'}）"
    )


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


__all__ = [
    "DEFAULT_HISTORY",
    "DEFAULT_SAMPLES",
    "DEFAULT_SEED",
    "SKIP_BAD_ANSWER",
    "SKIP_EMPTY_STIMULUS",
    "SKIP_NO_REPLY",
    "ReplyEvalUseCase",
]
