# src/interfaces/stacks/chat.py
"""闲聊链的组合根 —— 这一条薄：一个模型客户端 + 两个账本。

**跟回复链共用底层件、不共用壳**：模型客户端和调用账可以由入口传进来（一个进程里
只该有一个客户端、一份账），但用例、prompt、run 记录都是这一条链自己的
（plan §3.1：共用只读件和底层客户端，其余各自一份）。

`job_run.kind = "chat"`：后台按 kind 分开看 —— "这一轮替谁写了什么"和
"这一轮回了用户一句什么"是两件事。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from src.application.use_cases.chat_reply import ChatReplyUseCase
from src.infrastructure.adapters.llm.chat_advisor import LlmChatAdvisor
from src.infrastructure.adapters.llm.factory import build_llm_client
from src.infrastructure.adapters.llm.llm_adapter import OpenAiCompatibleLlmClient
from src.infrastructure.config import AppConfig, load_config
from src.infrastructure.persistence.call_log_impl import SqliteCallLog
from src.infrastructure.persistence.job_run_impl import SqliteJobRunLog

# job_run.kind 的名字在 `application/use_cases/run_record.py`（入口共用的字符串）。


@dataclass
class ChatStack:
    """装配好的闲聊那一条。用完记得 close()（外部传进来的件不归它关）。"""

    config: AppConfig
    chat: ChatReplyUseCase
    # 客户端在 `chat` 的 advisor 里，外面没人读 —— 不再单独露一份
    call_log: SqliteCallLog | None = field(default=None, repr=False)
    run_log: SqliteJobRunLog | None = field(default=None, repr=False)
    _owns_logs: bool = field(default=False, repr=False)

    def close(self) -> None:
        # **只关自己建的**：入口传进来的客户端/账本由它自己负责（回复栈那边同一个规矩）
        if self._owns_logs:
            if self.call_log is not None:
                self.call_log.close()
            if self.run_log is not None:
                self.run_log.close()

    def __enter__(self) -> "ChatStack":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def build_chat_stack(
    db_path: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    client: OpenAiCompatibleLlmClient | None = None,
    call_log: SqliteCallLog | None = None,
    run_log: SqliteJobRunLog | None = None,
) -> ChatStack:
    """装好闲聊那一条。传了客户端/账本就用外部的（调用方负责 close）——

    入口那边通常已经为了回复链建好了一个客户端和一份账，**再建第二份只会让
    "这一轮/今天花了多少"分成两本**，对不上。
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
    return ChatStack(
        config=config,
        chat=ChatReplyUseCase(advisor=LlmChatAdvisor(llm)),
        call_log=ledger,
        run_log=runs,
        _owns_logs=owns_logs,
    )


__all__ = ["ChatStack", "build_chat_stack"]
