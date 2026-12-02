# src/domain/entities/contact_ref.py
"""一个"联系人"到底是谁 —— 一对一联系人 vs **群聊联系人**。

一对一好办：整个会话就是对面那一个人，`session_id` 本身就是身份。

群聊不一样：会话里是**一群人**，值得建画像的是**群友**。所以群友也是"联系人"，
但它和一对一联系人**不是一回事**，必须显式包装成**群聊联系人**，不能混进同一个池子。
下面四条都是从真实群里量出来的，不是假想：

1. **群成员没有稳定 id**。实测 wechat-cli 在群里只给得到群昵称
   （`玖柒`、`hxy`、`FoeL`、`姐的冷酷零下八度`），拿不到 wxid。
   所以群聊联系人的身份键只能是 (会话, 群昵称)。

2. **同名 ≠ 同人，绝不做跨群合并**。实测 `玖柒` 同时出现在两个群里，
   两个群都是每天 10:24 推同一份「优课达早报」—— 看起来就是同一个人，
   但我们**没有任何依据**能证明。合并错了会把两个人的事迹、脾性混成一个人，
   比不合并坏得多，而且错了看不出来。所以群聊联系人**永远锚在他出现的那个群里**。

3. **昵称是弱身份**。实测它可能是空字符串（系统消息）、可能等于群名（解析没拆开的
   兜底），人还会改昵称。所以这个键要显式标成"弱"，别当成稳定外键使。

4. **群里有非人成员**。实测 `玖柒` 发的全是定时早报，是机器人；群里还有系统消息。
   所以"群成员"也要过"这是不是个人"的判定 —— 那一层属于按人分析，**尚未实现**
   （见 `domain/services/analysis_scope.py`）。

这个文件只定义**身份**，不做分析：谁是联系人、怎么唯一标识他、他的身份有多可靠。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.domain.entities.chat_session import ChatSession
from src.domain.services.session_scope import non_contact_reason

# 键里用 session_id 打头，而 session_id 形如 `12345678@chatroom` / `wxid_xxx` / `gh_xxx`，
# 不含冒号 —— 所以下面 `key` 的分隔符不会串味。
_SEP = "::"


class ContactScope(str, Enum):
    """这个联系人是怎么来的。"""

    DIRECT = "direct"  # 一对一：这个人就是这个会话
    GROUP = "group"    # 群聊联系人：这个人是某个群里的成员，且只属于这个群


@dataclass(frozen=True)
class ContactRef:
    """一个联系人的身份。**群聊联系人不是"缩小版的一对一联系人"**，是另一种东西：

    - 一对一：全局的，session_id 就是这个人；
    - 群聊：局部的，锚在 (会话, 群昵称) 上，出了这个群就不成立。
    """

    session_id: str
    scope: ContactScope
    member_name: str | None = None  # 群聊联系人是谁（群昵称）；一对一是 None

    @property
    def is_group_member(self) -> bool:
        return self.scope is ContactScope.GROUP

    @property
    def key(self) -> str:
        """稳定主键，将来画像/事实表按它存。

        群昵称编进键里，正是为了**从结构上不可能**把两个群里的同名成员合成一条 ——
        不是靠"记得别合并"，是靠键都对不上。
        """
        if self.scope is ContactScope.DIRECT:
            return f"direct{_SEP}{self.session_id}"
        return f"group{_SEP}{self.session_id}{_SEP}{self.member_name or ''}"

    @property
    def is_anonymous(self) -> bool:
        """群昵称是空的 —— 我们不知道这是谁（系统消息、解析兜底都会这样）。

        注意：**所有**群聊联系人的身份都是弱的（昵称会改、会撞、可能为空），
        这个属性只标出其中最没法用的那一种。
        """
        return self.is_group_member and not (self.member_name or "").strip()


def contact_scope(session: ChatSession) -> ContactScope:
    return ContactScope.GROUP if session.is_group else ContactScope.DIRECT


def direct_ref(session: ChatSession) -> ContactRef:
    """一对一联系人的身份。

    两种东西造不出联系人身份，这里都直接拒绝，而不是悄悄返回一个看着能用的值：

    1. **群聊**没有单一的"这个人" —— 硬取一个就等于默认整个群是一个人；
    2. **公众号/文件传输助手**这类压根不是人（判定在 `session_scope`，只有一份答案）。
       "谁算联系人"这件事不该有两套说法，所以这里复用同一条规则。
    """
    if session.is_group:
        raise ValueError(
            f"{session.session_id} 是群聊，没有单一联系人；"
            "群友要用 group_member_ref(session, 群昵称)"
        )
    reason = non_contact_reason(session)
    if reason is not None:
        raise ValueError(f"{session.session_id} 不是真人会话（{reason}），谈不上是联系人")
    return ContactRef(session_id=session.session_id, scope=ContactScope.DIRECT)


def group_member_ref(session: ChatSession, member_name: str | None) -> ContactRef:
    """群聊联系人的身份：某个群里的某个群友。"""
    if not session.is_group:
        raise ValueError(f"{session.session_id} 不是群聊，别按群成员记")
    return ContactRef(
        session_id=session.session_id,
        scope=ContactScope.GROUP,
        member_name=member_name,
    )
