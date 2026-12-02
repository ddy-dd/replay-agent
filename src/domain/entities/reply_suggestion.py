# src/domain/entities/reply_suggestion.py
"""回复建议 —— "这条消息我该怎么回"的产出。

一条建议只有两块：**回什么**（text）和**凭什么**（why）。why 必须指向材料里真实
存在的一条 —— 没依据的建议和编出来的没区别，用户没法判断该不该采纳。

纪律照旧：**模型只写文字，数字全部由代码算**。字数只如实展示，不再拿平均句长去判
"像不像我" —— 候选该多长，由模型按这段对话和要说的事自己判断，见
`interfaces/views/reply_advice.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AdviceBasis(str, Enum):
    """这次拿哪份画像当底 —— 直接决定建议值不值得信。

    分界线不是"有没有这个人的画像"，而是**有没有「我对 TA 的态度」**：
    同一个人对不同联系人是不同的样子，所以只有那一栏在，才算真的了解这段关系。
    """

    CONTACT = "contact"   # 已分析出「我对 TA 的态度」→ 用这个人的画像（最理想）
    USER = "user"         # 没有 → 用我的默认画像兜底
    NONE = "none"         # 默认画像也没有，只能靠你给的那句话判断

    @property
    def label(self) -> str:
        return {
            AdviceBasis.CONTACT: "我对 TA 的态度",
            AdviceBasis.USER: "默认画像兜底（还判断不出我对 TA 的态度）",
            AdviceBasis.NONE: "没有画像，只看这句话",
        }[self]


@dataclass(frozen=True)
class Suggestion:
    """一条候选回复。

    `text` 是**会被原样发出去**的东西，所以里面不该有"建议你""可以这样回"
    这类解释 —— 那些属于 `why`。
    """

    text: str
    why: str = ""

    @property
    def length(self) -> int:
        return len(self.text)


__all__ = ["AdviceBasis", "Suggestion"]
