# src/infrastructure/adapters/llm/reply_judge.py
"""用大模型当裁判 —— ReplyJudge 端口的实现。

只做三件事：拼 prompt、调模型、把返回的 json 翻译成 `Judgement`。翻译一律往
**保守**方向兜底：

- 分数不在 0~5 之间（写坏了、给了个 7 或者 "很好"）→ 当成**没评上**（None），
  不是夹到边界。夹了就等于把模型的错算进评测结果里，还看不出来。
- 没给 score 字段 / 给了 null → 没评上。
- `best` 必须是候选里**真实存在**的那一条，否则丢掉（模型爱复述、爱改写）——
  留着它会让报告里显示一条根本没写过的"最佳候选"。

温度默认 0：裁判跟抽事实是一类活儿（要**可复现**），跟写回复正相反。
两次判分不一样的话，"改完 prompt 有没有变好"就分不出来了。
"""

from __future__ import annotations

from collections.abc import Sequence

from src.application.dtos.reply_eval_result import SCALE_MAX
from src.application.ports.llm_client import LlmClient, LlmError
from src.application.ports.reply_judge import Judgement
from src.infrastructure.adapters.llm.prompt_templates import (
    build_judge_system,
    build_judge_user,
)

DEFAULT_TEMPERATURE = 0.0


class LlmReplyJudge:
    """只依赖 LlmClient 端口，换模型不用动这里。"""

    def __init__(self, client: LlmClient, *, temperature: float = DEFAULT_TEMPERATURE) -> None:
        self._client = client
        self._temperature = temperature

    @property
    def model(self) -> str:
        return self._client.model

    def judge(
        self,
        *,
        stimulus: str,
        actual: str,
        candidates: Sequence[str],
    ) -> Judgement:
        if not candidates:
            # 没候选可判（模型只说明了原因，或者一条都没写出来）—— 不发这次调用，
            # 省一次钱，也免得让裁判对着空气打分
            return Judgement(why="没有候选可判")
        try:
            data = self._client.complete_json(
                system=build_judge_system(),
                user=build_judge_user(
                    stimulus=stimulus, actual=actual, candidates=candidates
                ),
                temperature=self._temperature,
                purpose="judge:reply",
            )
        except LlmError as e:
            return Judgement(error=str(e))

        score = _parse_score(data.get("score"))
        best = str(data.get("best") or "").strip()
        if best not in {c.strip() for c in candidates}:
            best = ""
        return Judgement(score=score, best=best, why=str(data.get("why") or "").strip())


def _parse_score(raw: object) -> int | None:
    """分数只认 0~5 的整数。**写坏了就当没评上**，不夹到边界、不当成 0 分。"""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw.lstrip("-").isdigit():
            return None
    try:
        score = int(raw)
    except (TypeError, ValueError):
        return None
    return score if 0 <= score <= SCALE_MAX else None


__all__ = ["DEFAULT_TEMPERATURE", "LlmReplyJudge"]
