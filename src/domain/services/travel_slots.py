# src/domain/services/travel_slots.py
"""从一句话里抽出行程槽位 —— **纯规则，不调模型**。

为什么要规则而不是再加一次模型调用：

1. 槽位要**能核对**。你说「三天」，它就必须是 3；模型抽一次可能给 5，而且不报错。
2. 一次行程会聊好几轮，每轮都多一次调用不值当。
3. 抽不出来没关系 —— 原话还在 `TravelSession.turns` 里给模型看，槽位只是
   "代码确实记住了的东西"，不是理解能力的上限。

**抽不到的就不填**（空串 / 0），不猜、不补默认值。像「不想爬山」这种否决项，
进 `constraints` 是因为它有个明确的词（不想/不要/别/X）；更绕的说法留给原文，
别硬塞进槽位 —— 塞错了比没塞更糟（下一轮它会拿错的约束去排）。
"""

from __future__ import annotations

import re

from src.domain.entities.travel_session import TravelSlots

# 中文数字（只到"三十几"这一档；行程天数不会更大）
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}

# 「三天后出发」里的「三天」是**出发时间**，不是玩几天（2026-11-01 修）：
# 以前 `_DAYS` 会把"三天后"也吃成 days=3，用户说"三天后去"，槽位记成"玩三天"。
_DAYS = re.compile(
    r"(?<![\d])(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*天(?!\s*(?:以后|之后|后))"
)
# 「三天后/两天之后」—— 当出发时间记，进 when（跟 days 抢的是同一段字）
_WHEN_AFTER_DAYS = re.compile(
    r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*天\s*(?:以后|之后|后)"
)
_ORIGIN = re.compile(r"从\s*([一-龥]{2,6}?)\s*(?:出发|走|飞|坐)")
_ORIGIN_FIELD = re.compile(r"出发地[:：]\s*([一-龥]{2,6})")
# 「去杭州两天」要把天数切掉：所以用**非贪婪 + 后视**，见到数字/量词/动词/助词就停。
# 停词表是踩出来的（2026-10-27）：只写「玩/旅游/出差」时，「去成都吃火锅」会抽出
# 「成都吃火锅」、「去西湖边上走走」抽出「西湖边上走走」、「不去杭州了」抽出
# 「杭州了」—— 最后一个还会让 `is_new_trip` 误判成"换地方了"，把上一版行程清掉。
# `(?<![不别])` 是同一件事的另一半：否定的那句（「不去杭州了」）不当地名。
_DESTINATION = re.compile(
    # 「去**一趟**杭州」里的量词不能当地名（2026-11-01 修：以前抽出"一趟杭州"，
    # 目的地一错，is_new_trip 就误判成"换地方了"，把上一版行程清掉）
    r"(?<![不别])[去到]\s*(?:一?趟|一?次|一?个|下)?\s*([一-龥]{2,6}?)(?="
    r"吃|喝|玩|逛|看|走|耍|过|住|待|呆|游|旅|购|买|拍|泡|爬|滑|骑|坐|飞|开|来|回"
    r"|出差|过年|了|的|吧|呢|吗|啊|嘛|呀|再|先|就|要"
    r"|\d|[一二两三四五六七八九十]{1,3}\s*天|[，。！？,.\s]|$)"
)
_BUDGET = re.compile(r"预算\s*([0-9一二两三四五六七八九十百千万]{1,8})\s*(元|块|千|万)?")
_WHEN_WORDS = (
    "寒假", "暑假", "过年", "春节", "五一", "十一", "国庆", "周末",
    "下周", "下个月", "月底", "月初",
)
# 日期可以带年份前缀（「明年三月十五号」以前会把「明年」整段丢掉）
_WHEN_DATE = re.compile(
    r"((?:明年|今年)?\s*(?:\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*"
    r"(?:\d{1,2}|[一二三四五六七八九十]{1,3})\s*[日号])"
)
# 「明年一月」这种只到月份的；不能像以前那样 `[一-龥]{1,6}` 硬吃
# （「明年一月去杭州两天」会抽出「明年一月去杭州两」）。
_WHEN_RELATIVE = re.compile(
    r"(?:明年|今年)(?:(?:\d{1,2}|[一二三四五六七八九十]{1,2})\s*月"
    r"|[春夏秋冬](?:季|天)?|过年|年底|年初|年中)"
)
# 只说「明年」/「今年」、后面紧跟动作或标点 —— 年份本身就是有效信息
_WHEN_BARE_YEAR = re.compile(r"(?:明年|今年)(?=[去想到要在，。！？\s]|$)")
# 否决/约束：从**句首**认（"不想爬山"、"别排爬山"、"我带我妈"）。
# **不能只看句子中间有没有那个字** —— 真跑踩过：`规划 小林 寒假去杭州两天`
# 里有个「别」（小林），整句就被当成一条约束塞进槽位了。
_CONSTRAINT_START = re.compile(
    r"^(?:我(?:也|是)?)?(?:不想|不要去|不要|不排|不爬|不吃|不住|不带|别\S|受不了|怕)"
)
_CONSTRAINT_HINT = re.compile(r"带(?:娃|孩子|小孩|我妈|我爸|老人|父母)")
_CLAUSE_SPLIT = re.compile(r"[，,。；;！!？?\n]")

# 重新来一趟（同一句话里说了这些，就把槽位/上一版清掉，只保留联系人）
RESTART_WORDS = ("重新规划", "重新排", "重排", "从头来", "换个地方", "换个目的地", "不去这儿")
# 这趟不弄了 —— **词表不在这儿**（2026-11-01 挪到 `cancel_words`）：
# 主 Agent 也要认同一套词，而它不能 import 旅游链的模块。这里只是转出去，
# 让老的调用方（`dispatcher` / `travel_memory`）一行不用改。
from src.domain.services.cancel_words import CANCEL_WORDS, is_cancel


def extract_slots(text: str) -> TravelSlots:
    """抽这一句里说到的槽位；没说到的一律留空。"""
    raw = (text or "").strip()
    if not raw:
        return TravelSlots()

    destination = ""
    match = _DESTINATION.search(raw)
    if match:
        candidate = match.group(1).strip()
        # 「不想去杭州」「不要去杭州」是**否决**，不是这趟要去：不把杭州记成目的地。
        # 单字「不/别」在正则里已经挡掉了，这里补两个双字说法。
        prefix = raw[max(0, match.start() - 2):match.start()]
        if prefix.endswith(("不想", "不要")):
            candidate = ""
        # 「去两天」里那个「两天」是时长，不是地名（「深圳去两天」踩过）
        if candidate and not re.fullmatch(
            r"[一二两三四五六七八九十\d]{1,3}\s*天", candidate
        ):
            destination = candidate

    origin = ""
    match = _ORIGIN.search(raw) or _ORIGIN_FIELD.search(raw)
    if match:
        origin = match.group(1).strip()

    days = 0
    match = _DAYS.search(raw)
    if match:
        days = _to_int(match.group(1))

    budget = ""
    match = _BUDGET.search(raw)
    if match:
        # 原样留着（"两千"、"3000 块"）—— 别把它变成 2000，模型看得懂原话
        budget = match.group(0).strip()

    when = ""
    # **具体日期先认**（2026-11-01 修）：节日的词表里有「十一」，而它正是
    # 「十一月五号」的前两个字 —— 先跑词表的话，11 月的行程会被当成国庆排。
    # 顺序：具体日期 → 「三天后」这种相对天数 → 节日词（带边界判断）→ 光秃秃的年份。
    match = _WHEN_DATE.search(raw) or _WHEN_AFTER_DAYS.search(raw) or _WHEN_RELATIVE.search(raw)
    if match:
        when = match.group(0).strip()
    else:
        for word in _WHEN_WORDS:
            if _when_word_in(raw, word):
                when = word
                break
        else:
            match = _WHEN_BARE_YEAR.search(raw)
            if match:
                when = match.group(0).strip()

    constraints = tuple(_constraints(raw))
    return TravelSlots(
        destination=destination, origin=origin, when=when, days=days,
        budget=budget, constraints=constraints,
    )


def is_restart(text: str) -> bool:
    """这句是不是"重新来一趟"。

    **否定的不算**（2026-11-01 修）：`不要重新排，就在杭州玩玩` / `别重排了` 里的
    "重新排/重排"是在**否定**重排，以前照样返回 True —— 于是 travel_memory 把槽位、
    原话、上一版行程全清掉，用户明明在说"别动"，行程没了。
    `is_cancel` 早就做了整句判据，这里补上同一层意思（看每个命中词前面那个字）。
    """
    raw = (text or "").strip()
    for word in RESTART_WORDS:
        index = raw.find(word)
        while index >= 0:
            prefix = raw[max(0, index - 2):index]
            if not prefix.endswith(("不", "别", "甭", "勿", "不要", "不用", "不必")):
                return True
            index = raw.find(word, index + 1)
    return False


def is_new_trip(old: TravelSlots, new: TravelSlots) -> bool:
    """这句话是不是**另起一趟**：目的地换了就是另一趟（同一个会话里不会同时在排两个
    地方）。没提目的地就不算。"""
    return bool(new.destination) and bool(old.destination) and new.destination != old.destination


def _constraints(raw: str) -> list[str]:
    found: list[str] = []
    for clause in _CLAUSE_SPLIT.split(raw):
        piece = clause.strip()
        if not piece or len(piece) > 16:
            continue
        if _CONSTRAINT_START.search(piece) or _CONSTRAINT_HINT.search(piece):
            found.append(piece)
    return list(dict.fromkeys(found))


def _when_word_in(raw: str, word: str) -> bool:
    """节日词要认边界。

    「十一」是国庆，也是「十一月五号」的头两个字 —— 光用 `in` 会把 11 月的行程
    记成国庆（2026-11-01 修）。跟着「月/号/日」的那一次次不算。
    """
    if word != "十一":
        return word in raw
    for match in re.finditer("十一", raw):
        if raw[match.end():match.end() + 1] not in ("月", "号", "日"):
            return True
    return False


def _to_int(text: str) -> int:
    """「三」/「十二」/「俩」这种读成数字；读不出来就是 0（**不猜**）。"""
    raw = (text or "").strip()
    if not raw:
        return 0
    if raw.isdigit():
        return max(0, min(int(raw), 90))
    # 十 / 十一 / 二十 / 二十三
    if "十" in raw:
        head, _, tail = raw.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return max(0, min(tens * 10 + ones, 90))
    value = _CN_DIGITS.get(raw)
    return value if value is not None else 0


__all__ = [
    "CANCEL_WORDS",
    "RESTART_WORDS",
    "extract_slots",
    "is_cancel",
    "is_new_trip",
    "is_restart",
]
