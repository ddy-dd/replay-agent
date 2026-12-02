# src/application/dtos/analyst_draft.py
"""模型"写了字"的那部分 —— 从对话里读出的结论草稿。

它们是草稿（draft）而不是画像：**里面没有任何数字**，权重、支撑度、置信度
全部由用例算出来再填进去。所以这些结构体里只装文字和引用。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.contact_profile import Attitude, BasicFact
from src.domain.entities.fact import Fact
from src.domain.entities.scenes import Scene
from src.domain.entities.user_profile import UserTrait


@dataclass(frozen=True)
class ExtractDraft:
    """抽事实这一次的产出：**结论 + 模型原样吐的那段 json**。

    为什么要留着那段原文：一段对话的切口是 30 分钟的静默（`split_episodes`），
    同一件事被切成两段时，**下一段抽的时候得知道上一段读到哪了** —— 那段原文就是
    按人存起来的"简易记忆"（`extract_memo`），下次抽事实塞回 prompt 里当上下文。
    只有结论（`facts`）不够：结论是概括，模型看不到上一段最后一句在说什么。
    """

    facts: tuple[Fact, ...] = ()
    response: str = ""          # 模型原样吐的那段（`json.dumps` 回来的文本）


@dataclass(frozen=True)
class SceneText:
    """模型对某个场景的描述（场景本身来自代码算出的权重表，不是模型挑的）。"""

    scene: Scene
    description: str = ""      # 对方在这个场景下的表现
    my_response: str = ""      # 我在这个场景下该怎么回
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContactDraft:
    """关系卡的文字部分。fact_ids 已经在适配器里换成支撑度。"""

    basic_facts: tuple[BasicFact, ...] = ()
    scene_texts: tuple[SceneText, ...] = ()
    attitude: Attitude | None = None


@dataclass(frozen=True)
class ToneDraft:
    """用户画像里"我对这类人的口径"——只报关系类型和涉及谁，数字代码补。"""

    relation_type: str
    description: str = ""
    contacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class UserDraft:
    """用户画像的文字部分。"""

    traits: tuple[UserTrait, ...] = ()
    boundaries: tuple[str, ...] = ()
    tones: tuple[ToneDraft, ...] = ()
