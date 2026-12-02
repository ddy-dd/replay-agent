# src/application/dtos/reply_eval_result.py
"""评测的产出 —— 一条样本、一份报告。

**这里量的是"猜得准不准"，不是"回得好不好"。** 真实回复是标准答案，所以
"像我平时那样回"才算命中：他平时三个字，候选写三十个字，哪怕更得体也是错。
好不好的事归真人看（把候选和真实回复并排摆出来，一眼就知道）。

数字全在代码这边算，模型的活儿只有一件：**给候选打分**（`score`），
判定 hit/partial/miss 由 `verdict_of` 按分数划 —— 模型只给分不给结论，
就没法出现"打了 2 分却说你命中"这种自相矛盾。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from src.application.dtos.serialization import dump_time


HIT_SCORE = 4          # >= 4 算命中：有一条能直接顶替真实回复
PARTIAL_SCORE = 3      # 3 分算沾边：说的是同一件事，但没答到
SCALE_MAX = 5


def verdict_of(score: int | None) -> str:
    """分数 → 判定。**只在这一个地方划**，报告里各处的口径才不会飘。"""
    if score is None:
        return ""
    if score >= HIT_SCORE:
        return "hit"
    if score >= PARTIAL_SCORE:
        return "partial"
    return "miss"


@dataclass(frozen=True)
class EvalSample:
    """一条"把答案藏起来、让他猜我怎么回"的样本。"""

    session_id: str
    contact: str
    stimulus: str                     # 对方连着说的（要回的那句）
    actual: str                       # 我**真实**回的（藏起来，只给裁判看）
    when: datetime | None = None
    candidates: tuple[str, ...] = ()
    refusal: str = ""                 # 对某个说法的否决（"这个说法不能这么发"）
    score: int | None = None          # 0~5，None = 没评上
    best: str = ""                    # 裁判认为最接近真实回复的那条
    why: str = ""                     # 裁判为什么给这个分
    error: str = ""                   # 这条为什么没跑成（空 = 跑成了）
    # 对方那几句一条都看不到内容（全是语音/图片/链接）——**照样算分，只是标出来**。
    # 不丢：语音请求本来就该回，那正是要考的场景。但分数要单独说清楚 ——
    # 不然"命中率 5%"会被读成"agent 不行"，其实是题目压根没给内容。
    blind: bool = False
    elapsed_ms: int = 0

    @property
    def verdict(self) -> str:
        return verdict_of(self.score)

    @property
    def scored(self) -> bool:
        return self.score is not None

    @property
    def refusal_only(self) -> bool:
        """模型一条没写，只说明了这个说法为什么不能这么发 —— 有意的结果，不是失败。"""
        return not self.candidates and bool(self.refusal) and not self.error

    def to_detail(self) -> dict[str, object]:
        """这一条样本留在 `job_run.detail_json` 里的样子。

        题面、真实回复、候选、裁判的话**都留下**：它们是这一轮唯一的一份记录
        （不像画像那样在别处还有一份），删了这份评测就没法回头看了。
        """
        return {
            "when": dump_time(self.when) or "",
            "stimulus": self.stimulus,
            "actual": self.actual,
            "candidates": list(self.candidates),
            "refusal": self.refusal,
            "score": self.score,
            # `verdict` / `scored` 是 property（分数 → 判定只在 dtos 那一处划），
            # 存进来，页面就不必再推一遍那条规则
            "verdict": self.verdict,
            "scored": self.scored,
            "best": self.best,
            "why": self.why,
            "error": self.error,
            "blind": self.blind,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class EvalReport:
    """一轮评测。分母只说清楚，别让"命中率"看起来比实际结实。"""

    contact: str
    session_id: str
    samples: tuple[EvalSample, ...] = ()
    skipped: tuple[str, ...] = ()     # 抽不出来的样本（太短、占位符、对方说了我没回……）
    advisor_model: str = ""
    judge_model: str = ""
    elapsed_ms: int = 0
    usage: str = ""                   # 评测自己花掉的（由调用方填，它手里才有客户端）
    dry_run: bool = False             # 只抽了题、没跑模型：样本里没有候选
    blocked_reason: str = ""          # 非空 = 这轮压根没跑起来（名字没认出来）

    @property
    def scored(self) -> tuple[EvalSample, ...]:
        return tuple(s for s in self.samples if s.scored)

    @property
    def hits(self) -> int:
        return sum(1 for s in self.scored if s.verdict == "hit")

    @property
    def hit_rate(self) -> float:
        scored = self.scored
        return self.hits / len(scored) if scored else 0.0

    @property
    def mean_score(self) -> float:
        scored = self.scored
        return sum(s.score for s in scored if s.score is not None) / len(scored) if scored else 0.0

    @property
    def refused(self) -> tuple[EvalSample, ...]:
        return tuple(s for s in self.samples if s.refusal_only)

    @property
    def failed(self) -> tuple[EvalSample, ...]:
        """压根没跑出候选（被挡住 / 模型一个字都没写）—— 这条**没有可比的东西**。

        跟下一条分清楚：候选写出来了、只是裁判没给分，那是另一回事，别混着数。
        """
        return tuple(s for s in self.samples if s.error and not s.candidates)

    @property
    def blind(self) -> tuple[EvalSample, ...]:
        """对方那几句我们压根看不到内容（语音/图片）—— 分数得分开看。"""
        return tuple(s for s in self.samples if s.blind)

    @property
    def unscored(self) -> tuple[EvalSample, ...]:
        """候选有，分没评上（裁判答歪、或者调用失败）。

        **必须单独列出来**：它不进命中率的分母，要是报告里也不提，就等于悄悄
        把一条样本吞了 —— 分母小了、看起来还更漂亮。
        """
        return tuple(s for s in self.samples if s.candidates and not s.scored)

    @property
    def blocked(self) -> bool:
        return bool(self.blocked_reason)

    def to_detail(self) -> dict[str, object]:
        """一轮评测留给 `job_run` 的那份 —— **也是 `--out` 存下来的那份**
        （见 `interfaces/views/reply_eval_report.render_eval_json`）。

        字段名就是 `EvalReport` / `EvalSample` 的字段名。**补上那几个数是必须的**：
        `scored` / `hits` / `hit_rate` / `blind` 这些是报告上的 property，`asdict`
        带不出来 —— 而它们正是任务流水上要看的（跟 daily 补 `episodes_analyzed`
        一个道理）。
        """
        return {
            "contact": self.contact,
            "session_id": self.session_id,
            "advisor_model": self.advisor_model,
            "judge_model": self.judge_model,
            "dry_run": self.dry_run,
            "elapsed_ms": self.elapsed_ms,
            "usage": self.usage,
            "blocked_reason": self.blocked_reason,
            "skipped": list(self.skipped),
            "samples": [s.to_detail() for s in self.samples],
            "scored": len(self.scored),
            "hits": self.hits,
            "hit_rate": round(self.hit_rate, 4),
            "mean_score": round(self.mean_score, 3),
            "refused": len(self.refused),
            "blind": len(self.blind),
            "unscored": len(self.unscored),
            "failed": len(self.failed),
        }


__all__ = [
    "HIT_SCORE",
    "PARTIAL_SCORE",
    "SCALE_MAX",
    "EvalReport",
    "EvalSample",
    "verdict_of",
]
