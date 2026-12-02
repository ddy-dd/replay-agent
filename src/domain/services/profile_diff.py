# src/domain/services/profile_diff.py
"""两版画像差在哪 —— 纯函数：不碰库、不调模型、不联网。

后台管理要回答的是"这一版跟上一版不一样在哪"，所以把画像**摊平成一串带标签的
字段**再逐字段比：改过的、新增的、消失的分开列。

为什么摊平、而不是按结构一层层递归比：

- 画像的结构还会长（将来多几个字段），摊平只跟着多几行；
- "键"用的是**内容本身**（事实原话、场景标签）。LLM 把同一句话换了措辞，
  这里就会显示成「消失一条 + 新增一条」—— 这正是想让人看到的：文字真的变了，
  不该假装它没变。
- **证据规模和场景权重也进 diff**：它们变了说明这一版踩的事实更多/更近，是
  判断"这版为什么不一样"的依据。只是权重每次渲染都可能微动，看的时候知道
  它属于"数字在动"，不是文字改过。
- 平均句长、emoji 比例这类纯统计**不进**：它们跟画像的文字结论没有一一对应，
  混进来会把真正的变化淹掉。想看数字去看那张卡。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.scenes import scene_label


@dataclass(frozen=True)
class FieldDiff:
    """一个字段的变化。before / after 有一个是空的就是新增 / 消失。"""

    label: str
    before: str = ""
    after: str = ""

    @property
    def kind(self) -> str:
        if not self.before:
            return "added"
        if not self.after:
            return "removed"
        return "changed"


def flatten(profile: ContactProfile) -> dict[str, str]:
    """把画像摊成 {标签: 值}。标签带「基础｜」「场景｜」这样的前缀，界面上好分组。"""
    flat: dict[str, str] = {
        "证据｜已分析消息": f"{profile.evidence_messages} 条",
        "证据｜分析过的片段": f"{profile.evidence_episodes} 个",
        "证据｜事实": f"{profile.evidence_facts} 条",
    }
    for fact in profile.basic_facts:
        flat[f"基础｜{fact.statement}"] = f"支撑 {fact.support} 段 · 置信 {fact.confidence_label}"

    for facet in profile.scenes:
        name = scene_label(facet.scene)
        flat[f"场景｜{name}｜TA 的样子"] = facet.description
        flat[f"场景｜{name}｜我该怎么回"] = facet.my_response
        if facet.notes:
            flat[f"场景｜{name}｜备注"] = "；".join(facet.notes)
        flat[f"场景｜{name}｜权重"] = f"{facet.weight:.2f} {facet.trend_arrow}"

    attitude = profile.attitude
    if attitude is not None:
        for label, value in (
            ("关系", attitude.relationship),
            ("亲疏", attitude.closeness),
            ("我的态度", attitude.my_stance),
            ("典型回法", attitude.my_typical_reply),
        ):
            flat[f"态度｜{label}"] = value
        for index, item in enumerate(attitude.boundaries, 1):
            flat[f"态度｜我的边界 {index}"] = item
        for index, item in enumerate(attitude.open_loops, 1):
            flat[f"态度｜未了的事 {index}"] = item
    return flat


def diff_profiles(before: ContactProfile, after: ContactProfile) -> tuple[FieldDiff, ...]:
    """`after` 相对 `before` 变了什么。

    要求两版都在：第一版没有"上一版"，那不是 diff，是"什么都还没有"
    （调用方该说的是那句话，而不是给一份"全都是新增"的东西充数）。
    """
    new = flatten(after)
    old = flatten(before)
    changed: list[FieldDiff] = []
    added: list[FieldDiff] = []
    removed: list[FieldDiff] = []
    for label, value in new.items():
        was = old.get(label) or ""
        if not was:
            if value:
                added.append(FieldDiff(label=label, after=value))
        elif was != value:
            changed.append(FieldDiff(label=label, before=was, after=value))
    for label, value in old.items():
        if value and not (new.get(label) or ""):
            removed.append(FieldDiff(label=label, before=value))
    # 先列改过的：那是"这一版真做了什么"，其余是增删
    return tuple(changed + added + removed)
