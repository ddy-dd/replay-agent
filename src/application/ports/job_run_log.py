# src/application/ports/job_run_log.py
"""一轮任务的流水 —— 谁跑的、几点开始、跑完没有、干了些什么。

**为什么单开一张表**：`llm_call` 记的是"每次模型调用"，回答不了"这一轮到底干了
什么"。一轮任务里有一大半步骤压根不碰模型 —— 刷通讯录、探每个人最后一条消息是
几点的、定名单 —— 一行调用账都不会留下。而"今晚为什么没刷妈妈"的答案多半就在
这几步里：没进名单、被当成公众号挡掉了、探测失败（**探测失败 != 没聊过**）。

规矩跟调用账一样：时间存本地文本（排序即时间序）、**记账是旁路**（写不进去就
吭一声，不带崩这轮任务）、读的口子留给后台管理。

一行 run 的状态，两个字段就分得开：

    finished_at 有值、error 空     跑完了，没崩
    finished_at 有值、error 非空   跑着跑着炸了（炸在哪写在 error 里）
    finished_at 是 NULL           没跑到结尾（被 kill、机器睡了、进程被重启）

**先落开始、跑完再补结尾**，就是为了最后那种情况也能留下一行 —— 那恰恰是最该
被看见的一种失败：什么都不留的话，它跟"这一轮压根没跑"看着一模一样。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True)
class JobRun:
    """一轮任务。`detail` 是**这一轮自己的东西**，原样存、原样给（daily 存的是
    那份 DailyReport）—— 端口不认识它的形状，也不该认识：换一个入口就是换一份
    detail，表结构一行不用改。"""

    kind: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str = ""
    detail: Mapping[str, Any] = field(default_factory=dict)
    id: int = 0                         # 由库分配

    @property
    def finished(self) -> bool:
        """跑到结尾了没有。**没跑到结尾的不许当成"跑完了、只是没内容"** ——
        这是两回事，页面上要分开说。"""
        return self.finished_at is not None

    @property
    def ok(self) -> bool:
        """跑到结尾了、而且没炸。

        **它不管"这轮算不算成功"**：没配 key 退 2、模型全灭退 3，都是"跑完了"
        （`ok=True`），那两件事在 detail 里（`llm_missing` / `model_broken`）。
        "进程没崩"和"活儿干成了"是两回事，混成一个字段就再也分不开了。
        """
        return self.finished and not self.error

    @property
    def elapsed_ms(self) -> int | None:
        """跑了多久（毫秒）。**没跑到结尾就是 None，不是 0** ——

        0 会显示成"一瞬间跑完了"，而"不知道跑了多久"跟它完全是两回事（见
        `finished`）。让这一列可能是空的，页面就被逼着如实说"没跑完"，
        而不是顺手打一个看着正常的数。
        """
        if self.started_at is None or self.finished_at is None:
            return None
        return int((self.finished_at - self.started_at).total_seconds() * 1000)


class JobRunLog(Protocol):
    """任务流水的读写口。写的是跑任务的那边，读的是后台管理。

    实现见 `infrastructure/persistence/job_run_impl.py`（`SqliteJobRunLog`）。
    """

    def start(self, kind: str, *, at: datetime | None = None) -> int:
        """落一行"开始了"，返回它的 id。**先写、再跑**（见模块开头）。"""
        ...

    def finish(
        self,
        run_id: int,
        *,
        at: datetime | None = None,
        error: str = "",
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """补上结尾。`error` 非空表示跑着炸了，`detail` 是这一轮自己的东西。"""
        ...

    def get(self, run_id: int) -> JobRun | None: ...

    def recent(self, *, limit: int = 30, kind: str = "") -> list[JobRun]:
        """从新到旧。`kind` 空着就是所有入口的混着排。"""
        ...

    def available(self) -> bool:
        """这个库到底有没有任务流水（一轮都没跑过、又是只读打开时是没有的）。

        后台管理要如实说这件事：否则页面上"0 轮"既可能是真没跑过、也可能是
        这张表还没建起来，看着一样、意思完全不同。
        """
        ...


__all__ = ["JobRun", "JobRunLog"]
