# src/domain/entities/scenes.py
"""一级场景词表 —— 固定骨架，不允许 LLM 自造一级场景。

固定一级场景是为了：跨联系人可比较、可统计权重、prompt 里能精确挑选。
具体表现由 LLM 在该场景下自由描述（二级描述是自由文本）。

新增场景要谨慎：老数据里的场景标签会变成"没见过的场景"，一律按 OTHER 处理。
"""

from __future__ import annotations

from enum import Enum


class Scene(str, Enum):
    CHAT = "chat"          # 闲聊 / 吐槽 / 分享日常
    REQUEST = "request"    # 求助 / 请托 / 要东西
    WORK = "work"          # 工作正事 / 学习事务
    EMOTION = "emotion"    # 情绪低落 / 倾诉 / 需要安慰
    PLAN = "plan"          # 约事 / 安排时间地点
    CONFLICT = "conflict"  # 矛盾 / 争执 / 冷淡
    GREETING = "greeting"  # 寒暄 / 节日 / 生日 / 应酬
    OTHER = "other"        # 其他 / 判不出来


SCENE_LABELS: dict[Scene, str] = {
    Scene.CHAT: "闲聊/吐槽",
    Scene.REQUEST: "求助/请托",
    Scene.WORK: "工作/正事",
    Scene.EMOTION: "情绪/倾诉",
    Scene.PLAN: "约事/安排",
    Scene.CONFLICT: "矛盾/冲突",
    Scene.GREETING: "寒暄/应酬",
    Scene.OTHER: "其他",
}

# 给 LLM 的场景说明，写 prompt 时直接拼进去
SCENE_GUIDE = "\n".join(
    f"- {scene.value}: {label}" for scene, label in SCENE_LABELS.items()
)


def scene_label(scene: Scene) -> str:
    return SCENE_LABELS.get(scene, scene.value)

#####保存没识别出来的原值，方便排查与优化
def parse_scene(value: object, *, unknown: list[str] | None = None) -> Scene:
    """把 LLM 返回的字符串转成 Scene，认不出来算 OTHER（不抛异常）。

    **认不出来的原值可以顺手记进 `unknown`**（传一个 list 进来就行）—— 排查用：
    模型到底写了哪些我们没见过的说法，攒起来就知道该往词表里加什么。
    不传就等于丢掉：读库、读 payload 的那些调用不需要（那边存的是我们自己写进去的值，
    认不出来说明数据坏了，不是词表不够）。

    原值**按模型写的原样记**，不做 strip/lower 之外的改动 —— 要优化的正是"它写了什么"。
    """
    if isinstance(value, Scene):
        return value
    text = str(value or "").strip().lower()
    if text in Scene._value2member_map_:
        return Scene(text)
    # 容忍 LLM 直接回中文标签
    for scene, label in SCENE_LABELS.items():
        if text and (text == label or text in label):
            return scene
    if unknown is not None and text:
        unknown.append(str(value).strip())
    return Scene.OTHER
