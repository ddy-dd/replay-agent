# src/infrastructure/adapters/wechat_cli/wechat_cli_adapter.py
"""wechat-cli 适配器 —— 实现 application/ports 里的 WeChatGateway。

数据全部来自本机的 wechat-cli 子进程调用（只读，任何写操作都不做）：

    wechat-cli [--account X] sessions --limit N --format json
    wechat-cli [--account X] history <chat> --limit N --offset M [--start-time …] --format json
    wechat-cli [--account X] members <群名> --format json     # 群成员，用于拆发送人
    wechat-cli [--account X] contacts --limit N --format json # 通讯录（底册）

本层只负责「调用 + 拿 JSON」，字段到领域实体的映射在 output_parser.py。

**查询一律用 username（wxid），不用昵称。** 实测 `history` 认 wxid 和备注，
**不认昵称** —— 拿昵称去查会得到"找不到聊天对象"，而且要等真出事了才发现。
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime

from src.application.dtos.history_page import HistoryPage
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.known_contact import KnownContact

from .output_parser import (
    OutputFormatError,
    parse_contacts,
    parse_history,
    parse_sessions,
)


class WeChatCliError(WeChatGatewayError):
    """wechat-cli 调用失败：没装 / 没 init / 账号不存在 / 查询报错 / 超时。

    继承应用层的 WeChatGatewayError，这样用例层能按端口异常处理，
    不用知道底下是子进程还是别的实现。
    """


# wechat-cli 说"这个会话一条消息都没有"时的措辞。**这是量出来的，不是猜的**：
#
#     $ wechat-cli history wxid_am1xd7tpms2821 --limit 1 --format json
#     退出码 1，stdout 空，stderr：找不到 团县委工作人员 的消息记录
#
# 注意它**回显的是解析后的备注名**；而名字压根解析不出来时是另一句话：
#
#     找不到聊天对象: 不存在的名字xyz
#
# 两种措辞都算"没有记录"—— 对一个**通讯录里有、却查不到聊天对象**的人来说，
# "没聊过"就是事实。真正要留神的是**别的**失败（超时、CLI 挂了、库读不了），
# 那些措辞不在这里，会照常抛出去让人下轮重试。
_NO_RECORDS_PHRASES = ("找不到聊天对象", "的消息记录")

# 通讯录一次要多少条。实测 2825 人、一次调用约 0.5 秒，所以直接要够；不传
# `--limit` 的话 wechat-cli 只给 50 条，会把底册悄悄截断。
CONTACT_SCAN_LIMIT = 20_000


def _format_time(value: datetime) -> str:
    """wechat-cli 的 --start-time/--end-time 接受 'YYYY-MM-DD HH:MM'。

    时间戳本身是分钟精度，这里按分钟向下取整，正好覆盖该分钟内的全部消息。
    """
    return value.strftime("%Y-%m-%d %H:%M")


@dataclass
class WeChatCliAdapter:
    """通过子进程调用 wechat-cli 的网关实现。"""

    executable: str = "wechat-cli"
    account: str | None = None        # 多账号时用 --account 指定，None 用默认账号
    config_path: str | None = None    # 直接用 --config 指定 config.json
    timeout: int = 120                # 单次调用超时（秒）

    # 群成员显示名缓存，避免同一轮同步反复解析群成员
    _member_cache: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)

    # ---- 端口实现 ----

    def fetch_sessions(self, limit: int = 50) -> list[ChatSession]:
        payload = self._run_json(["sessions", "--limit", str(limit)])
        return parse_sessions(payload)

    def fetch_history(
        self,
        session: ChatSession,
        limit: int = 200,
        offset: int = 0,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> HistoryPage:
        # **一律用 session_id 查，不用显示名。** 显示名可能是昵称 —— 而实测
        # `history` 认 wxid、认群 id、认备注，**不认昵称**：
        #     history wxid_xxx   ✓        history 备注名 ✓        history 昵称 ✗
        # 没设备注的联系人（底册里绝大多数）显示名就只能是昵称，拿它查必失败。
        args = [
            "history", session.session_id or session.display_name,
            "--limit", str(limit),
            "--offset", str(offset),
        ]
        if start_time is not None:
            args += ["--start-time", _format_time(start_time)]
        if end_time is not None:
            args += ["--end-time", _format_time(end_time)]

        payload = self._run_json(args)

        # 群聊要先把成员名喂给解析器，否则 `发送人: 正文` 拆不开
        # 以 wechat-cli 返回的 is_group 为准（session 可能是调用方临时拼的）
        known_senders: tuple[str, ...] = ()
        if payload.get("is_group"):
            group_name = str(payload.get("chat") or session.display_name)
            known_senders = self._group_member_names(session.session_id, group_name)

        return parse_history(payload, known_senders)

    def fetch_contacts(self, limit: int = 0) -> list[KnownContact]:
        """通讯录。**一次要够**，与消息同步同一个道理。

        实测：不传 `--limit` 时 wechat-cli **只给 50 条**。这份通讯录有 2825 人，
        于是"底册"会安安静静地只装进 50 个人 —— 而且看不出来是个 bug，
        只会觉得"我的联系人就这么多"。所以这里永远显式给一个足够大的数。
        """
        args = ["contacts", "--format", "json", "--limit", str(limit or CONTACT_SCAN_LIMIT)]
        return parse_contacts(self._run_json(args))

    def fetch_last_message_time(self, contact: KnownContact) -> datetime | None:
        """问"这个人最后一条消息是几点的"。用 wxid 查，见模块文档。

        **三种结果必须分得开**，而 CLI 只在 stderr 的一句中文里告诉你区别
        （实测措辞，见 `_NO_RECORDS_PHRASES`）：

            有记录              → 退出码 0，stdout 是 JSON
            没聊过              → 退出码 1，"找不到 <它的备注名> 的消息记录"   ← 结论
            其它任何失败        → 退出码 1 / 超时 / CLI 不在 ……               ← 没结论，抛错

        拿不准的一律当"没结论"抛出去：一次查询抖动被记成"这人从没聊过"，
        他就永久地不进画像名单了，而且从结果上看不出来。
        """
        try:
            payload = self._run_json(
                ["history", contact.username, "--limit", "1", "--format", "json"],
                blank_means_none=True,
            )
        except (WeChatCliError, OutputFormatError) as e:
            if any(phrase in str(e) for phrase in _NO_RECORDS_PHRASES):
                return None
            raise
        if payload is None:
            # 退出码 0 但 stdout 是空的：同样是"一条都没有"。实测没遇到过，
            # 留着是防 CLI 改行为 —— 那种情况下当"没聊过"比当"格式坏了"合理。
            return None

        page = parse_history(payload)
        stamps = [message.timestamp for message in page.messages]
        if not stamps and (page.unparsed or page.failures):
            # **有一行解析不出来，就拿不到"最后一条是几点"** —— 这时候说 None
            # 会被 `contact_book` 记成"从没聊过"并且**再也不查**（`pending_probe`
            # 只看 probed_at）。一次 CLI 改版或一行格式抖动就能让一个人永久消失
            # 在画像名单外，而且从结果上看不出来。宁可报"没结论"，下轮重试。
            raise WeChatCliError(
                f"history 返回了 {len(page.unparsed)} 行看不懂"
                + (f" / {len(page.failures)} 条查询失败" if page.failures else "")
                + f" —— 不敢断定「{contact.display_name or contact.username}」没聊过"
            )
        # --limit 1 拿到的就是最新一条；取 max 只是不依赖"CLI 保证给我几条"
        return max(stamps) if stamps else None

    # ---- 子进程调用 ----

    def _build_command(self, args: list[str]) -> list[str]:
        cmd = [self.executable]
        if self.account:
            cmd += ["--account", self.account]
        if self.config_path:
            cmd += ["--config", self.config_path]
        return cmd + args

    def _run_json(self, args: list[str], *, blank_means_none: bool = False) -> object | None:
        """跑一条 wechat-cli 命令并解析 stdout 的 JSON。

        `blank_means_none=True` 时，**退出码 0 + stdout 为空**当作"没有内容"
        返回 None，而不是当成格式错误。这是实测出来的：`history` 查一个存在的
        会话、但那会话一条消息都没有时，退出码是 0，stdout 是空的，
        只有 stderr 上有一句"找不到 X 的消息记录"。见 `fetch_last_message_time`。
        """
        cmd = self._build_command(args)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError as e:
            raise WeChatCliError(
                f"找不到可执行文件 {self.executable!r}，请先安装 wechat-cli 或指定 executable"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise WeChatCliError(f"wechat-cli 超时（>{self.timeout}s）：{' '.join(cmd)}") from e

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise WeChatCliError(
                f"wechat-cli 退出码 {proc.returncode}：{detail or ' '.join(cmd)}\n"
                f"提示：确认已执行过 `wechat-cli init`，且账号数据目录可读。"
            )

        if blank_means_none and not proc.stdout.strip():
            return None

        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise OutputFormatError(
                f"wechat-cli 输出不是合法 JSON（可能版本不匹配）：{proc.stdout[:200]!r}"
            ) from e

    def _group_member_names(self, session_id: str, group_name: str) -> tuple[str, ...]:
        """群成员显示名。查询失败不影响消息同步，只是发送人可能解析不出来。"""
        if session_id in self._member_cache:
            return self._member_cache[session_id]
        try:
            payload = self._run_json(["members", group_name])
        except (WeChatCliError, OutputFormatError):
            self._member_cache[session_id] = ()
            return ()

        members: list[str] = []
        if isinstance(payload, dict):
            for item in payload.get("members") or ():
                if isinstance(item, dict):
                    name = str(item.get("display_name") or item.get("nick_name") or "").strip()
                    if name:
                        members.append(name)
        names = tuple(dict.fromkeys(members))  # 去重且保序
        self._member_cache[session_id] = names
        return names
