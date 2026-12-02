# src/application/ports/profile_analyst.py
""""读对话的人"端口 —— 应用层只管要结论，不管 prompt 长什么样、模型是谁。

为什么要有这一层：抽事实/渲染画像的活儿里混着三件事 —— 写 prompt、调模型、
把返回的 json 翻译成领域对象。这三件都是**外部世界的细节**（换模型、换 prompt
只影响这里），所以整体打包成一个端口，用例里看到的只有领域对象。

实现见 infrastructure/adapters/llm/profile_analyst.py。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from src.application.dtos.analyst_draft import ContactDraft, ExtractDraft, UserDraft
from src.domain.entities.chat_message import ChatMessage
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.user_profile import StyleStats
from src.domain.repositories.profile_repo import ExtractResponse
from src.domain.services.profile_statistics import FactGroup, SceneWeight


@runtime_checkable
class ProfileAnalyst(Protocol):
    """从聊天记录里读出结论（失败的实现细节由 LlmError 抛出）。

    实现见 `infrastructure/adapters/llm/profile_analyst.py`（`LlmProfileAnalyst`）。
    """

    @property
    def model(self) -> str:
        """当前用的模型名（记进事实表，便于回溯）。"""

    def extract_facts(
        self,
        episode: ConversationEpisode,
        *,
        display_name: str,
        now: datetime,
        unknown_scenes: list[str] | None = None,
        previous: Sequence[ExtractResponse] = (),
    ) -> ExtractDraft:
        """从一段对话里抽事实。**确实没有事实**就返回空结论 —— 那是正常结果。

        但"模型没照格式回"不是这个意思，那种情况要抛 `LlmError`：用例拿到空结论
        会认为这段分析过了、以后不再看它，所以格式错误绝不能被当成"没有事实"。

        `unknown_scenes` 是**旁路**：传了 list 就把"模型写的一级场景里我们没认出来的
        原值"追加进去（见 `domain.entities.scenes.parse_scene`）。用例拿它拼一条提醒，
        不传就纯丢弃 —— 它不影响返回的事实。

        `previous` 是这人**前面几段**抽出来的原文（新的在后），塞进 prompt 当上下文 ——
        一段对话常被 30 分钟的静默窗口切成两段，没有它模型会把同一件事拆成两件事分析。
        返回的 `ExtractDraft.response` 是模型这次原样吐的那段，用例存起来给下一段用。
        """

    def compose_contact(
        self,
        *,
        display_name: str,
        is_group: bool,
        weights: Sequence[SceneWeight],
        groups: Sequence[FactGroup],
        messages: Sequence[ChatMessage],
        episode_count: int = 0,
        evidence_messages: int = 0,
        previous: ContactProfile | None = None,
        unknown_scenes: list[str] | None = None,
    ) -> ContactDraft | None:
        """把事实清单写成关系卡的文字部分。

        `messages` 是**整个聊天**（统计口径）；`evidence_messages` 是**已分析片段**
        的条数（证据口径）—— 两个数不一样，别让模型以为事实清单是从整个聊天里来的。

        `previous` 是上一版的关系卡（首次建卡为 None）。给了就**在它上面改**，
        没给就从头写 —— 交回来的都是一张**完整的**新版卡，不是差量。

        **一条事实都没有时返回 `None`**（不是空 `ContactDraft`）：
        目的在用例那边 —— 零证据时保住上一版文字，而不是写一张空卡把它抹掉。
        """

    def compose_user(
        self,
        *,
        style: StyleStats,
        groups: Sequence[FactGroup],
        contacts: int = 0,
    ) -> UserDraft:
        """把"关于我"的事实写成用户画像的文字部分。

        `contacts` 是这些事实覆盖了**几个联系人** —— 得由调用方数（它手里才有
        事实的 session_id），别在适配器里拿"有几条不同的结论"去顶。
        """
