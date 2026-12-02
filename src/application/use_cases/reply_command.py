# src/application/use_cases/reply_command.py
"""把用户那一整句话拆成「问谁」和「关于什么」。

`reply_cli` 的输入是两个参数（名字 + `--said`），而人在微信里打出来的是一整句话：
「帮我回复小红关于借钱」。中间差的这一步就是这里 —— 拆完照样交给同一个
`ReplySuggestionUseCase`，用例那边一行不用改。

**只认死的句式，这是故意的**（能一眼核对的规则好过推演出来的多层判断）。规则就两条：

    前缀：必须命中 `PREFIXES` 里的一个，命中不了就算没听懂
    切分：名字和后面那截之间，**先出现的**切点赢（关于 / 标点 / 换行，见 `CUTS`）

不命中就**直说没听懂**，并把句式回给用户。

**规则先走，模型只在规则拆不出名字时补一次**（`parse_command`）：显式前缀和切点都在
下面这张死表里，常见的「帮我回复，妈，关于周末吃饭」它自己就能拆。只有格式怪到规则
拆不出名字时，才让配好的 `[parser]` 模型补一次；**调用失败、返回不合法、说这不是
回复请求** —— 全都落回规则的空结果，由调用方回 `USAGE`。死规则免费、离线、行为可
预测，这条链永远不至于"免费 API 挂了机器人就不会说话"。

拆出来的两截各有去处：

    name   -> `ReplySuggestionUseCase.prepare(name=...)`，认人那套原样复用
    focus  -> 进 `ReplyBrief.focus`：既参与记忆检索（「借钱」这个词很有用），
              也写进 prompt（不然模型只对着最近几条挑一个话题答，很可能答的不是他要问的）

`focus` 空着是**正常**的 —— 「帮我回复小红」照样能用：对方在等什么，库里知道。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 必须命中的前缀。**长的排前面**：「我要怎么回复」是以「我要怎么回」开头的，
# 按短的先切会把「复」剩进名字里。所以下面按长度倒序排一次再匹配（别手工维护顺序）。
PREFIXES: tuple[str, ...] = (
    "帮我回复一下", "帮我回一下",
    "帮我回复", "帮我回",
    "我要怎么回复", "我要怎么回",
    "我该怎么回复", "我该怎么回",
    "应该怎么回复", "应该怎么回",
    "要怎么回复", "要怎么回",
    "怎么回复", "怎么回",
    "回复一下", "回复",
)

# 名字和后面那截之间的切点。**先出现的赢** —— 「帮我回复小红，她说周末来不来」
# 里逗号比「关于」早，那逗号说了算。
#
# **空格不算切点，这是踩过的**：库里有联系人叫「阿文 3.10」，备注名里带空格。
# 把空格当切点的话，这人会被拆成「阿文」+ 重点「3.10」—— 而且他没法绕过去，
# 空格就在名字里。所以「帮我回复 小红 关于 借钱」那种写法靠「关于」切开，
# 前后多出来的空格由 `_tidy` 收掉，不靠空格切。换行照样算（粘一整段时用得上）。
CUTS: tuple[str, ...] = (
    "关于",
    "，", "。", "！", "？", "；", "：", "、",
    ",", ";", ":", "!", "?", "\n",
)

# 首尾要刮掉的零碎（用户很容易带个引号或句号）
_TRIM = " \t\r\n，。！？；：、,.!?;:「」『』【】()（）\"'“”‘’《》"

_PREFIXES = tuple(sorted(PREFIXES, key=len, reverse=True))

USAGE = (
    "没听懂你要问谁。这样跟我说：\n"
    "  帮我回复 小红 关于 借钱\n"
    "（后半截可以省：帮我回复 小红）"
)


@dataclass(frozen=True)
class ReplyCommand:
    """用户那一句话拆出来的东西。

    `raw` 原样留着：回显给用户、写进流水，都用它 —— 出问题时第一个要看的就是
    "他到底说了什么"，而不是我们解析成了什么。
    """

    raw: str = ""
    name: str = ""
    focus: str = ""     # 「关于」后面那截；空着就是没说，不是错

    @property
    def ok(self) -> bool:
        return bool(self.name)


@dataclass(frozen=True)
class EntryReading:
    """**入口那一次调用**读出来的全部东西。

    2026-10-22 合并：以前是两处各调一次模型（一处判"走哪条链"、一处拆"替谁、关于什么"），
    现在是**一次读全**，所以这两个结果装在同一个包里 —— 判链和拆句本来问的就是同一句话。

    `intent` 是普通字符串（`reply` / `travel` / `unknown`）：这个文件的定位是"拆句"，
    不该反过来 import 路由那边的常量。认不出来的值由 `CommandRouter` 挡掉。
    """

    intent: str = ""
    command: ReplyCommand = field(default_factory=ReplyCommand)
    # 模型原样吐的 json / 失败原因 —— **只给后台看**，判断只看上面两个字段
    data: dict[str, object] | None = None
    error: str = ""
    note: str = ""


def parse(text: str) -> ReplyCommand:
    """拆。拆不出来就返回一个 `name` 为空的命令（`ok` 是 False），不抛异常。"""
    raw = (text or "").strip()
    rest = raw
    for prefix in _PREFIXES:
        if rest.startswith(prefix):
            rest = rest[len(prefix):].strip()
            break
    else:
        return ReplyCommand(raw=raw)
    name, focus = _split(rest)
    return ReplyCommand(raw=raw, name=name, focus=focus)


def parse_command(
    text: str,
    trace: dict[str, object] | None = None,
) -> ReplyCommand:
    """把这句话拆成命令 —— **只走死规则**。

    这里是**所有入口唯一的拆句口**：命令行、企业微信都调它，别处再抄一份就早晚走偏。

    **模型那一档不在这儿了**（2026-10-22 合并）：入口只调一次模型、那一次同时给出
    "走哪条链 + 替谁、关于什么"（见 `CommandRouter` 的 `entry`）。规则拆不出来的那句，
    入口那边已经问过模型；模型也没读出来才走到这儿，那就按空结果回使用说明，不猜。

    `trace` 是给后台看的"这一次到底走了哪条路"。**只写展示信息，不参与判断** ——
    不传它的时候行为跟以前一模一样。
    """
    if trace is not None:
        trace.clear()
        trace.update({"source": "rules", "model": "", "data": None, "error": "", "note": ""})

    command = parse(text)
    if trace is not None:
        trace.update(name=command.name, focus=command.focus, ok=command.ok)
        if not command.ok:
            trace["note"] = "死规则没拆出名字（入口那一档也没读出来）"
    return command


def split_known_name(name: str, display_name: str) -> tuple[str, str]:
    """名字后面直接粘着原话时，用**已知联系人**的名字把它切开。

    「回复小林你好高冷哦」没有标点、也没有「关于」，死规则和模型都只能
    把整串当名字。认人那一步靠子串匹配能认出「小林」，但后面那截原话
    没人接住 —— 备料时就会因为"没有要回的那句"挡住。

    这里只做一件确定的事：解析出的名字**以这个联系人名开头**，就把后面剩下的
    当要回的那句。联系人的名字里可能带空格（「阿文 3.10」），所以**只认开头
    完全一致**，不猜简称、不做模糊匹配 —— 认不准就整串交给原来的路。

    返回 (联系人名, 后面那截)。不匹配时后半截是空串。
    """
    name = (name or "").strip()
    display = (display_name or "").strip()
    if not display or not name.startswith(display):
        return name, ""
    rest = name[len(display):].lstrip(_TRIM).strip()
    return display, rest


def _split(rest: str) -> tuple[str, str]:
    # 前缀后面紧跟的标点不算名字的一部分：「帮我回复，妈，关于周末吃饭」里
    # 那个逗号是用户顺手打的，不是"名字为空"。不剥掉的话名字会切在第一个逗号上，
    # 这人就永远问不到（真机上踩到的）。
    rest = rest.lstrip(_TRIM)
    best = len(rest)
    skip = 0
    for cut in CUTS:
        at = rest.find(cut)
        if at < 0 or at > best:
            continue
        if at == best and len(cut) <= skip:
            continue
        best, skip = at, len(cut)
    focus = _tidy(rest[best + skip:])
    # 「帮我回复 小红 关于 借钱」是在空格上切开的，所以「关于」还在后半截的开头 ——
    # 它不是重点的一部分，剥掉。**只剥开头这一个**：中间出现的「关于」是用户的话。
    if focus.startswith("关于"):
        focus = _tidy(focus[len("关于"):])
    return _tidy(rest[:best]), focus


def _tidy(text: str) -> str:
    return text.strip().strip(_TRIM).strip()


__all__ = [
    "CUTS",
    "PREFIXES",
    "ReplyCommand",
    "USAGE",
    "parse",
    "parse_command",
    "split_known_name",
]
