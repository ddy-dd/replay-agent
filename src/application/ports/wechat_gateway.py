# src/application/ports/wechat_gateway.py
"""微信数据网关端口 —— 由 infrastructure/adapters/wechat_cli 实现。

应用层只认这个 Protocol，不关心数据是调 wechat-cli 子进程拿的，
还是以后换成别的数据源（导出文件、MCP、HTTP 服务……）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from src.application.dtos.history_page import HistoryPage
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.known_contact import KnownContact


class WeChatGatewayError(RuntimeError):
    """网关调用失败：数据源不可用、查询报错、超时、未初始化……"""


@runtime_checkable
class WeChatGateway(Protocol):
    """拉取微信会话与消息的能力。

    实现见 `infrastructure/adapters/wechat_cli/wechat_cli_adapter.py`（`WeChatCliAdapter`，
    底层调 `wechat-cli`）。
    """

    def fetch_sessions(self, limit: int = 50) -> list[ChatSession]:
        """拉取最近会话列表，按最新消息时间倒序。"""

    def fetch_history(
        self,
        session: ChatSession,
        limit: int = 200,
        offset: int = 0,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> HistoryPage:
        """拉取某个会话的消息。limit/offset 从最新一条往前数。"""

    def fetch_contacts(self, limit: int = 0) -> list[KnownContact]:
        """拉取通讯录（含公众号、群、系统会话 —— 过滤是领域层的事）。

        和 `fetch_sessions` 的区别是这个**跟聊没聊过无关**：会话列表里只有聊过天的，
        通讯录里有我加过的所有人。这正是"底册"要的东西 —— 分得清谁是新加的联系人。
        返回的 `KnownContact` 只有身份三件套（username/昵称/备注），
        其余字段是底册自己的账，由仓储填。

        `limit=0` 表示"由实现决定一个够用的数"。**别以为 0 就是不限** ——
        wechat-cli 那边不传 `--limit` 只会给 50 条，底册会被悄悄截断。
        """

    def fetch_last_message_time(self, contact: KnownContact) -> datetime | None:
        """这个联系人最后一条消息是几点的。

        **三种结果必须分得开**，这是这个方法的全部意义：

        - 返回时间   → 聊过，时间就是最后一条
        - 返回 None  → **确定**从没聊过
        - 抛 WeChatGatewayError → 查询失败，**不知道**有没有聊过

        把后两种混成一回事是要出事的：一次网络抖动会被记成"这人从没聊过"，
        然后他就永久地不进画像名单了 —— 而且从结果上看不出来。
        数据源怎么把这两种情形分开，是**实现自己的事**（wechat-cli 那边靠
        一句中文措辞，见适配器里的 `_NO_RECORDS_PHRASES`）。
        """
