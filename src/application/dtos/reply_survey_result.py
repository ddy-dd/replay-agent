# src/application/dtos/reply_survey_result.py
"""题面普查 —— 花钱跑基线之前，先看清楚**有多少题、题面实不实**。

它不解题，只数题：每个聊天能当样本的对话有多少段、其中多少段题面是空的
（对方那几句全是语音/图片，我们压根不知道他说了什么）。数出来的是**抽样器
自己认的账**（`ReplyEvalUseCase.survey` 走的是跟真跑同一份 `_mine`），
所以"他们说能出 12 道"和"真跑时抽到 12 道"是同一件事。

三个数得分开看，合起来会看错：

- `questions`：能当样本的段数 —— 但群聊那些跑不通（回复链挡群聊），
  所以"真能跑的"是 `runnable`；
- `blind`：题目出了、内容看不见。**不剔除**（语音请求本来就该回，那正是要考的
  场景），但分数要单独说 —— 不然"命中率 5%"会被读成"agent 不行"；
- `skips`：挖废的段数，按原因分开。它是"题为什么只有这么点"的答案。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class SurveyRow:
    """一个聊天的题面。"""

    session_id: str
    contact: str
    is_group: bool = False
    messages: int = 0                 # 本地这个聊天一共多少条消息
    questions: int = 0                # 其中能当样本的段数
    blind: int = 0                    # 题面全是语音/图片的那几道
    skips: tuple[tuple[str, int], ...] = ()   # 挖废的原因 → 几处（多的在前）
    last_at: datetime | None = None   # 最近一条消息的时间

    @property
    def runnable(self) -> int:
        """能真跑的题数。**群聊一律算 0**（不是"少一点"）：

        回复链对群聊是直接挡掉的（`domain/services/analysis_scope.py`），所以群里的题
        跑起来只会得到一屏"群聊会话不推给 agent"。剔除它们不是美化，是别让人
        照着一个跑不出东西的数去安排基线。
        """
        return 0 if self.is_group else self.questions

    @property
    def skip_total(self) -> int:
        return sum(count for _, count in self.skips)


@dataclass(frozen=True)
class SurveyReport:
    """一次普查。`rows` 里只有**有消息的**聊天 —— 一条消息都没有的那些数在 `empty`。"""

    rows: tuple[SurveyRow, ...] = ()
    scanned: int = 0                  # 扫了几个会话（含空的）
    empty: int = 0                    # 其中消息一条都没有的
    history: int = 0                  # 每个聊天往回看了多少条消息

    @property
    def questions(self) -> int:
        return sum(row.questions for row in self.rows)

    @property
    def runnable(self) -> int:
        return sum(row.runnable for row in self.rows)

    @property
    def group_questions(self) -> int:
        """群聊里的题 —— 出得了，但跑不通（见 `SurveyRow.runnable`）。"""
        return sum(row.questions for row in self.rows if row.is_group)

    @property
    def blind(self) -> int:
        return sum(row.blind for row in self.rows)

    @property
    def skip_counts(self) -> tuple[tuple[str, int], ...]:
        """挖废的原因各几处（所有聊天加一起），多的在前。"""
        counts: dict[str, int] = {}
        for row in self.rows:
            for kind, count in row.skips:
                counts[kind] = counts.get(kind, 0) + count
        return tuple(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))

    @property
    def worth_opening(self) -> tuple[SurveyRow, ...]:
        """**该去微信里点开哪几个聊天**：有盲猜题的，按盲猜题数从多到少。

        语音转写是后到的 —— 点开那个聊天、再同步一次，题面才会由 `[语音]` 变成
        真的话。所以"盲猜题最多"就是"点开它最值"。
        """
        rows = [row for row in self.rows if row.blind > 0]
        return tuple(sorted(rows, key=lambda r: (-r.blind, -r.questions, r.contact)))


__all__ = ["SurveyReport", "SurveyRow"]
