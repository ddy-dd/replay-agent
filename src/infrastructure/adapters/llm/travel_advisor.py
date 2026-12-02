# src/infrastructure/adapters/llm/travel_advisor.py
"""把材料读成一份旅游 brief —— TravelAdvisor 端口的实现。

只做三件事：拼 prompt、调模型、把返回的 json 翻译成 `TravelDraft`。翻译一律往
**保守**方向兜底：

- 结论没有文字（空名字 / 空偏好）→ 丢掉，不猜；
- `confidence` 认不出来 → 当成 `inferred`（标成"猜的"是安全的那一侧，
  反过来把猜的说成"TA 明说过"是要出事的）；
- `who` 认不出来 → 当成 `contact`（这份 brief 问的就是 TA），但**不给它编依据**；
- `evidence` 只收字符串，收不下的丢掉 —— 留一条编出来的出处比没有出处更坏。

温度默认 0：归纳跟抽事实是一类活儿（要**可复现**），跟写回复正相反。换个问法
结论就大变的话，这份 brief 也没法拿去跟下一版比。
"""

from __future__ import annotations

import time

from src.application.dtos.travel_result import (
    AVOID,
    INFERRED,
    KNOWN,
    WANT,
    WHO_BOTH,
    WHO_CONTACT,
    WHO_USER,
    TravelDestination,
    TravelNote,
)
from src.application.ports.llm_client import LlmClient, LlmError
from src.application.ports.travel_advisor import TravelDraft
from src.infrastructure.adapters.llm.prompt_templates import (
    build_travel_system,
    build_travel_user,
)

DEFAULT_TEMPERATURE = 0.0
PURPOSE = "travel:preference"

# 上限：模型偶尔会一口气列十几条，摆到人面前反而看不清。
MAX_DESTINATIONS = 8
MAX_NOTES = 12
MAX_UNKNOWN = 8
MAX_EVIDENCE_PER_ITEM = 3

_WHO = {WHO_CONTACT, WHO_USER, WHO_BOTH}


class LlmTravelAdvisor:
    """只依赖 LlmClient 端口，换模型不用动这里。"""

    def __init__(self, client: LlmClient, *, temperature: float = DEFAULT_TEMPERATURE) -> None:
        self._client = client
        self._temperature = temperature

    @property
    def model(self) -> str:
        return self._client.model

    def read(self, evidence) -> TravelDraft:
        started = time.monotonic()
        try:
            data = self._client.complete_json(
                system=build_travel_system(),
                user=build_travel_user(evidence),
                temperature=self._temperature,
                purpose=PURPOSE,
            )
        except LlmError as e:
            # 调用挂了是**这一轮没给成**，不是"材料里没提过"：`failed` 标上，
            # 别让上层把它读成"这个人没聊过旅游"（那是个有意的结论）。
            return TravelDraft(
                failed=True,
                model=self.model,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                warnings=(f"模型没读成：{e}",),
            )

        elapsed = int((time.monotonic() - started) * 1000)
        if not isinstance(data, dict):
            return TravelDraft(
                failed=True,
                model=self.model,
                elapsed_ms=elapsed,
                warnings=("模型返回的不是一个 json 对象",),
            )
        return TravelDraft(
            destinations=_destinations(data.get("destinations")),
            preferences=_notes(data.get("preferences")),
            constraints=_notes(data.get("constraints")),
            unknown=_texts(data.get("unknown"), limit=MAX_UNKNOWN),
            model=self.model,
            elapsed_ms=elapsed,
        )


def _destinations(raw: object) -> tuple[TravelDestination, ...]:
    out: list[TravelDestination] = []
    for item in _items(raw, limit=MAX_DESTINATIONS):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        polarity = str(item.get("polarity") or "").strip().lower()
        out.append(
            TravelDestination(
                name=name,
                polarity=AVOID if polarity == AVOID else WANT,
                who=_who(item.get("who")),
                confidence=_confidence(item.get("confidence")),
                evidence=_texts(item.get("evidence"), limit=MAX_EVIDENCE_PER_ITEM),
                note=str(item.get("note") or "").strip(),
            )
        )
    return tuple(out)


def _notes(raw: object) -> tuple[TravelNote, ...]:
    out: list[TravelNote] = []
    for item in _items(raw, limit=MAX_NOTES):
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        out.append(
            TravelNote(
                text=text,
                who=_who(item.get("who")),
                confidence=_confidence(item.get("confidence")),
                evidence=_texts(item.get("evidence"), limit=MAX_EVIDENCE_PER_ITEM),
            )
        )
    return tuple(out)


def _items(raw: object, *, limit: int) -> list[dict]:
    """只收"是对象的那些项"。模型偶尔把数组写成字符串，那种整条丢掉。"""
    if not isinstance(raw, list):
        return []
    return [item for item in raw[:limit] if isinstance(item, dict)]


def _texts(raw: object, *, limit: int) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    out = [str(item).strip() for item in raw if isinstance(item, (str, int, float))]
    return tuple(text for text in out if text)[:limit]


def _who(raw: object) -> str:
    text = str(raw or "").strip().lower()
    return text if text in _WHO else WHO_CONTACT


def _confidence(raw: object) -> str:
    text = str(raw or "").strip().lower()
    return KNOWN if text == KNOWN else INFERRED


__all__ = [
    "DEFAULT_TEMPERATURE",
    "MAX_DESTINATIONS",
    "MAX_NOTES",
    "PURPOSE",
    "LlmTravelAdvisor",
]
