# src/interfaces/stacks/agent.py
"""主 Agent 的组合根 —— 薄：一个模型客户端 + 两个账本 + 一个 advisor。

跟 `chat.py` / `travel.py` 一个样子。**子 Agent 的工具表不在这儿装**：
那几个工具要调各条链的"开栈口"，而开栈口是入口装好的（`dispatcher` 手里就有），
所以由 `interfaces/bot/main_agent.py` 在跑之前现装 —— 这一格只负责"主 Agent 用哪个模型"。

`job_run.kind = "agent"`：一轮"主 Agent 调度"和它派下去的子 Agent 是**两行**
（子 Agent 那行带着 `parent_run_id`），后台看得出来谁派了谁。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.infrastructure.adapters.llm.agent_advisor import LlmAgentAdvisor
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.agent_cache_impl import SqliteAgentCache
from src.infrastructure.persistence.agent_session_impl import SqliteAgentSessionStore
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog

# job_run.kind 的名字在 `application/use_cases/run_record.py`（入口共用的字符串）。


@dataclass
class AgentStack:
    """装配好的主 Agent。用完记得 close()（外部传进来的件不归它关）。"""

    config: AppConfig
    advisor: LlmAgentAdvisor
    # **`client` / `max_turns` 不露在栈上**：客户端在 advisor 里，轮数在构造
    # advisor 时就用掉了，外面没有任何人读。露出来只是同一份东西挂两处。
    call_log: SqliteCallLog | None = field(default=None, repr=False)
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    # 子 Agent 结论缓存 + 人机确认的待答状态（都是这个会话自己的状态，跟流水分开）
    cache: SqliteAgentCache | None = field(default=None, repr=False)
    sessions: SqliteAgentSessionStore | None = field(default=None, repr=False)
    _owns_logs: bool = field(default=False, repr=False)

    def close(self) -> None:
        if self._owns_logs:
            if self.call_log is not None:
                self.call_log.close()
            if self.run_log is not None:
                self.run_log.close()
        # 这两样一直是这里建的（入口不传），所以总是自己关；关之前顺手清过期的
        # （缓存和待答都有 30 分钟窗口，不清的话表只增不减）
        if self.cache is not None:
            self.cache.purge()
            self.cache.close()
        if self.sessions is not None:
            self.sessions.purge()
            self.sessions.close()

    def __enter__(self) -> "AgentStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_agent_stack(
    db_path: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    call_log: SqliteCallLog | None = None,
    run_log: SqliteJobRunLog | None = None,
) -> AgentStack:
    """装好主 Agent。传了客户端/账本就用外部的（调用方负责 close）—— 跟别的链一个规矩：
    入口那边已经有一份账了，再建第二份会让"这一轮花了多少"分成两本。

    模型用 `compose` 那一档（要会写中文、要会传话）—— 跟旅游/闲聊同一档，
    换模型时只改一处。
    """
    config = load_config(config_path)
    db = Path(db_path or config.db_path)

    ledger = call_log
    runs = run_log
    owns_logs = False
    if ledger is None or runs is None:
        owns_logs = True
        ledger = ledger or SqliteCallLog(db)
        runs = runs or SqliteJobRunLog(db)

    llm = client or build_llm_client(
        config, config.llm.model_for("compose"), call_log=ledger
    )
    return AgentStack(
        config=config,
        advisor=LlmAgentAdvisor(llm, max_turns=config.agent.max_turns),
        call_log=ledger,
        run_log=runs,
        cache=SqliteAgentCache(db),
        sessions=SqliteAgentSessionStore(db),
        _owns_logs=owns_logs,
    )


def clear_agent_pending(db_path: str | Path | None = None, chat_id: str = "") -> None:
    """把这个会话的「待答」清掉（跟 `travel_note` 一个路子：入口每句话只动一行）。

    为什么需要它：用户说「算了」时，`Dispatcher` 把句子**直接**送进行程链去清
    这一趟，绕过了主 Agent；而主 Agent 手里那条「我刚才问了你一句」的状态还在，
    30 分钟内下一句话会被当成上一问的答案。入口在岔路口顺手清一下，省得两边打架。

    读不到 / 写不进就当没有（它只是状态，不该把用户那句话卡住）。
    """
    if not chat_id:
        return
    try:
        db = Path(db_path) if db_path else load_config().db_path
        with SqliteAgentSessionStore(db) as store:
            store.clear(chat_id)
    except Exception:  # noqa: BLE001 —— 清状态失败不该影响这次回答
        return


__all__ = [
    "AgentStack",
    "build_agent_stack",
    "clear_agent_pending",
]
