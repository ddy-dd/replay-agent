# src/application/ports/reply_judge.py
"""裁判端口 —— 给"猜得准不准"打分的那张嘴。

评测要有数字，就得有人判"这条候选跟真实回复像不像"。判的人可以是模型（现在的
实现），也可以是你自己（把候选并排打出来、手动标）—— 所以这里是端口，
用例只管"要一个 0~5 的分"，不管是谁给的。

**只让它给分，不让它下结论。** hit/partial/miss 由代码按分数划（见 `verdict_of`）：
模型的活儿越少，"分数"和"判定"打架的机会就越少。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Judgement:
    """一次打分。**没评出来是 `score=None`，不是 0 分** —— 0 分是"会出事的"，
    跟"这次没评上"差着十万八千里，混在一起会把评测结果拉垮。"""

    score: int | None = None
    best: str = ""        # 最接近真实回复的那条候选（模型自己挑的）
    why: str = ""
    error: str = ""       # 没评出来的原因

    @property
    def ok(self) -> bool:
        return self.score is not None


@runtime_checkable
class ReplyJudge(Protocol):
    """给评测的候选打分（0~5，`None` = 没评上，不是 0 分）。

    实现见 `infrastructure/adapters/llm/reply_judge.py`（`LlmReplyJudge`）。
    """

    @property
    def model(self) -> str:
        """谁在打分（写进报告，便于回溯是哪一版判的）。"""

    def judge(
        self,
        *,
        stimulus: str,
        actual: str,
        candidates: Sequence[str],
    ) -> Judgement:
        """`actual` 是我真实回的话（标准答案），`candidates` 是要判的候选。

        判据是"像不像我会说的" —— 不是"哪条更得体"。
        """
