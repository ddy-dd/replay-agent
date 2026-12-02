# src/infrastructure/persistence/message_repo_impl.py
"""SQLite 版消息仓储 —— 本地落库，供后续 RAG / 画像 / 回复建议使用。

两张表：chat_session（会话元信息）+ chat_message（消息），
message_id 是主键，重复同步走 INSERT OR IGNORE 天然幂等。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from src.domain.entities.chat_message import (
    ChatMessage,
    MessageContentType,
    SenderRole,
)
from src.application.dtos.serialization import dump_time, load_time, now_text

from src.domain.entities.chat_session import ChatSession, SessionRef
from src.domain.repositories.message_repo import MessageRepository

# **不要 `SELECT *`**：表会加列，行映射只读它认识的字段；查询也只取这些。
_SESSION_COLUMNS = (
    "session_id, display_name, is_group, unread_count, "
    "last_message_preview, last_message_type, last_message_time"
)
_MESSAGE_COLUMNS = (
    "message_id, session_id, sender_name, sender_role, content, content_type, "
    "timestamp, reply_to, raw_content"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_session (
    session_id           TEXT PRIMARY KEY,
    display_name         TEXT NOT NULL,
    is_group             INTEGER NOT NULL DEFAULT 0,
    unread_count         INTEGER NOT NULL DEFAULT 0,
    last_message_preview TEXT NOT NULL DEFAULT '',
    last_message_type    TEXT NOT NULL DEFAULT '',
    last_message_time    TEXT,
    synced_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_message (
    message_id   TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    sender_name  TEXT NOT NULL DEFAULT '',
    sender_role  TEXT NOT NULL,
    content      TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL,
    timestamp    TEXT NOT NULL,
    reply_to     TEXT,
    raw_content  TEXT,
    synced_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_message_session_time
    ON chat_message (session_id, timestamp);
"""

_SESSION_UPSERT = """
INSERT INTO chat_session (
    session_id, display_name, is_group, unread_count,
    last_message_preview, last_message_type, last_message_time, synced_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(session_id) DO UPDATE SET
    display_name         = excluded.display_name,
    is_group             = excluded.is_group,
    unread_count         = excluded.unread_count,
    last_message_preview = excluded.last_message_preview,
    last_message_type    = excluded.last_message_type,
    last_message_time    = excluded.last_message_time,
    synced_at            = excluded.synced_at
"""

# `save_messages` 专用的会话 upsert。**不碰尾巴那四列**（unread / preview / type /
# time）：调用方手里的 `ChatSession` 往往是同步前查出来的旧快照，拿它整行覆盖
# 会把"已经拉到的最新一条"顶回旧值，`last_message_time` 一倒退，水位线
# （incremental sync）就会把同一批消息再拉一遍。尾巴在消息插完后由库里最新的
# 那条校正（见 `_refresh_session_tail`）。
_SESSION_TOUCH = """
INSERT INTO chat_session (
    session_id, display_name, is_group, unread_count,
    last_message_preview, last_message_type, last_message_time, synced_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(session_id) DO UPDATE SET
    display_name = CASE WHEN excluded.display_name <> ''
                        THEN excluded.display_name ELSE chat_session.display_name END,
    is_group     = excluded.is_group,
    synced_at    = excluded.synced_at
"""

# 把会话尾巴校正成**库里真正最后一条**：不是调用方传进来的那条。
# 同一分钟有多条时按 rowid 倒序（入库顺序就是对话顺序，见 list_messages 的说明）。
_REFRESH_SESSION_TAIL = """
UPDATE chat_session SET
    last_message_time = (
        SELECT MAX(timestamp) FROM chat_message WHERE session_id = ?),
    last_message_preview = COALESCE((
        SELECT content FROM chat_message WHERE session_id = ?
         ORDER BY timestamp DESC, rowid DESC LIMIT 1), last_message_preview),
    last_message_type = COALESCE((
        SELECT content_type FROM chat_message WHERE session_id = ?
         ORDER BY timestamp DESC, rowid DESC LIMIT 1), last_message_type)
 WHERE session_id = ?
"""

_MESSAGE_INSERT = """
INSERT OR IGNORE INTO chat_message (
    message_id, session_id, sender_name, sender_role,
    content, content_type, timestamp, reply_to, raw_content, synced_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# 占位符升级时删掉旧行，见 _stale_placeholders 的说明。
# **一次升级只顶掉一行**（ORDER BY + LIMIT 1 是这条规矩的落地）：同一个人在同一秒
# 连发两条语音很常见，那时候库里躺着两条一模一样的「[语音]」—— 只转写了其中一条时，
# 不加限量的 DELETE 会把**没转写的那条兄弟行**一起带走，静默少一条消息。
# 代价是"删哪一条"只能按 message_id 定序挑（旧占位行的 id 里编了正文哈希，
# 而那正是它和新行不一样的原因，没法反推出来）；挑错也只是挑到兄弟行上，
# 下次同步它还会回来，不像是"整组删光"那样丢得无声无息。
_PLACEHOLDER_DELETE = """
DELETE FROM chat_message
 WHERE message_id IN (
     SELECT message_id FROM chat_message
      WHERE session_id = ? AND timestamp = ? AND sender_name = ?
        AND content = ? AND message_id != ?
      ORDER BY message_id LIMIT 1)
"""


class SqliteMessageRepository(MessageRepository):
    """把会话与消息存进本地 SQLite 文件。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db") -> None:
        self._path = Path(db_path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ---- 生命周期 ----

    @property
    def db_path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteMessageRepository":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 会话 ----

    def save_sessions(self, sessions: Sequence[ChatSession]) -> int:
        rows = [
            (
                s.session_id,
                s.display_name,
                int(s.is_group),
                s.unread_count,
                s.last_message_preview,
                s.last_message_type,
                dump_time(s.last_message_time),
                now_text(),
            )
            for s in sessions
        ]
        if not rows:
            return 0
        before = self._conn.total_changes
        with self._conn:
            self._conn.executemany(_SESSION_UPSERT, rows)
        return self._conn.total_changes - before

    def list_sessions(self, limit: int = 20, only_unread: bool = False) -> list[ChatSession]:
        sql = f"SELECT {_SESSION_COLUMNS} FROM chat_session"
        params: list[object] = []
        if only_unread:
            sql += " WHERE unread_count > 0"
        # 没有时间戳的排最后
        sql += " ORDER BY (last_message_time IS NULL), last_message_time DESC LIMIT ?"
        params.append(limit)
        return [_row_to_session(r) for r in self._conn.execute(sql, params)]

    def list_session_refs(self, limit: int = 20) -> list[SessionRef]:
        """认人用的窄投影：4 列，不取 `last_message_preview` 那种正文。

        扫几百个会话时省的是内存和读盘量；命中之后调用方才按 id 取完整会话。
        """
        sql = (
            "SELECT session_id, display_name, unread_count, last_message_time"
            " FROM chat_session"
            " ORDER BY (last_message_time IS NULL), last_message_time DESC LIMIT ?"
        )
        return [
            SessionRef(
                session_id=row["session_id"],
                display_name=row["display_name"],
                unread_count=int(row["unread_count"] or 0),
                last_message_time=load_time(row["last_message_time"]),
            )
            for row in self._conn.execute(sql, (limit,))
        ]

    def get_session(self, session_id: str) -> ChatSession | None:
        row = self._conn.execute(
            f"SELECT {_SESSION_COLUMNS} FROM chat_session WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return _row_to_session(row) if row else None

    def delete_sessions(self, session_ids: Sequence[str]) -> int:
        if not session_ids:
            return 0
        placeholders = ",".join("?" * len(session_ids))
        with self._conn:
            # 消息先删。**这里没有 FOREIGN KEY**（schema 里没建），顺序只是让
            # "只剩会话行"这种半截状态不出现，别以为有约束兜底。
            self._conn.execute(
                f"DELETE FROM chat_message WHERE session_id IN ({placeholders})",
                list(session_ids),
            )
            removed = self._conn.execute(
                f"DELETE FROM chat_session WHERE session_id IN ({placeholders})",
                list(session_ids),
            ).rowcount
        # **只数会话行**：`total_changes` 把消息行也算进去，再拿 min 去夹 ——
        # 传两个 id、其中一个不存在时，"删掉 2 个会话"其实是 1 个（2026-11-02 修）
        return max(int(removed or 0), 0)

    # ---- 消息 ----

    def save_messages(self, session: ChatSession, messages: Sequence[ChatMessage]) -> int:
        # 只碰身份字段，尾巴留给插完消息之后的库里校正 —— 调用方的 session
        # 可能是同步前查出来的，拿它覆盖会让 last_message_time 倒退。
        with self._conn:
            self._conn.execute(
                _SESSION_TOUCH,
                (
                    session.session_id, session.display_name, int(session.is_group),
                    session.unread_count, session.last_message_preview,
                    session.last_message_type, dump_time(session.last_message_time), now_text(),
                ),
            )
        rows = [
            (
                m.message_id,
                m.session_id,
                m.sender_name,
                m.sender_role.value,
                m.content,
                m.content_type.value,
                dump_time(m.timestamp),
                m.reply_to,
                m.raw_content,
                now_text(),
            )
            for m in messages
        ]
        if not rows:
            return 0
        stale = _stale_placeholders(messages)
        # 只报**真正插进去**多少条。不能拿 total_changes 交差：占位行的清理
        # （删旧的回复占位）也算 change，于是"新增 2"有可能其实是"删 1 插 1" ——
        # 数字对不上，解释起来就没底。插入和删除分开数。
        with self._conn:
            if stale:
                self._conn.executemany(_PLACEHOLDER_DELETE, stale)
            mark = self._conn.total_changes
            self._conn.executemany(_MESSAGE_INSERT, rows)
            saved = self._conn.total_changes - mark
            # 尾巴按库里真正的最新一条重算（转写升级后正文也在这里跟上）。
            # 这行 UPDATE 也是 change，所以先量 saved 再跑它。
            self._conn.execute(
                _REFRESH_SESSION_TAIL,
                (session.session_id, session.session_id, session.session_id, session.session_id),
            )
        return saved

    def list_messages(
        self,
        session_id: str,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChatMessage]:
        sql = f"SELECT {_MESSAGE_COLUMNS} FROM chat_message WHERE session_id = ?"
        params: list[object] = [session_id]
        if since is not None:
            sql += " AND timestamp >= ?"
            params.append(dump_time(since))
        if until is not None:
            sql += " AND timestamp <= ?"
            params.append(dump_time(until))
        # 同一分钟内按**入库顺序**排，不是按 message_id。wechat-cli 只给到分钟，
        # message_id 里编的是发送人+正文哈希 —— 拿它当同一分钟的先后顺序等于随机排
        # （库里一分钟最多 93 条）。入库顺序来自 wechat-cli 返回的原始顺序，才是真实的
        # 对话先后；`pending_reply` 判断"最后一条是不是我发的"全靠这个。
        sql += " ORDER BY timestamp, rowid LIMIT ? OFFSET ?"
        params += [limit, offset]
        return [_row_to_message(r) for r in self._conn.execute(sql, params)]

    def messages_by_ids(self, message_ids: Sequence[str]) -> list[ChatMessage]:
        """按 id 取消息（按时间正序返回）。**自己开一条只读连接** —— 跟
        跟工具那条路一致：它可能在工作线程里被调用，而共享连接不能跨线程用。
        """
        ids = [mid for mid in message_ids if mid]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        # **带上 rowid 当同分钟的次序键**（2026-11-02）：`message_id` 里编的是正文
        # 哈希，同一分钟内按它排等于随机 —— `list_messages` 早就改用 rowid 了，
        # 这条"取原文"的路没跟上，模型会把同一分钟的两句话看成说反了。
        sql = (
            f"SELECT {_MESSAGE_COLUMNS}, rowid AS _rowid FROM chat_message"
            f" WHERE message_id IN ({placeholders})"
        )
        conn = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            rows = list(conn.execute(sql, ids))
        finally:
            conn.close()
        pairs = [(_row_to_message(row), int(row["_rowid"])) for row in rows]
        pairs.sort(key=lambda pair: (pair[0].timestamp, pair[1]))
        return [message for message, _ in pairs]

    def latest_message_time(self, session_id: str) -> datetime | None:
        row = self._conn.execute(
            "SELECT MAX(timestamp) AS ts FROM chat_message WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return load_time(row["ts"]) if row else None

    def count_messages(self, session_id: str | None = None) -> int:
        if session_id is None:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM chat_message").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM chat_message WHERE session_id = ?", (session_id,)
            ).fetchone()
        return int(row["n"])


def _stale_placeholders(
    messages: Sequence[ChatMessage],
) -> list[tuple[str, str | None, str, str, str]]:
    """找出"被升级过的占位符"旧行，返回要删掉的参数。

    背景：微信的语音转写是**后到的** —— 你必须点开那个聊天，微信才把转写结果写进本地库。
    所以同一条语音会先后两次进到我们这里：先是「[语音]」，过几天变成「[语音] 转写文字」。

    而 message_id 里编了正文哈希（**正是为了这一步**：内容变了就该当成新的一条），
    正文一变，ID 就变了 —— 会插出一条新行。旧的那条裸占位符行必须删掉，否则：
    同一句话在库里出现两遍（一遍看不到内容、一遍能看），片段里重复，统计跟着虚高。

    判定故意做得很窄：只有当新内容是「语音 + 转写文字」、而库里同（会话/时间/发送人）
    下躺着正文就是「[语音]」的行时，才删它 —— 而且**一条升级只删一行**（见
    `_PLACEHOLDER_DELETE`）：同一秒连发的两条语音，不能被一次转写带走两条。
    """
    stale: list[tuple[str, str | None, str, str, str]] = []
    for message in messages:
        if message.content_type is not MessageContentType.VOICE:
            continue
        tag = message.content.split("]", 1)[0] + "]"      # 「[语音] 文字」->「[语音]」
        if len(message.content) <= len(tag):
            continue                                      # 后面没跟文字，不是升级
        stale.append(
            (
                message.session_id,
                dump_time(message.timestamp),
                message.sender_name,
                tag,
                message.message_id,
            )
        )
    return stale


def _row_to_session(row: sqlite3.Row) -> ChatSession:
    return ChatSession(
        session_id=row["session_id"],
        display_name=row["display_name"],
        is_group=bool(row["is_group"]),
        unread_count=int(row["unread_count"]),
        last_message_preview=row["last_message_preview"],
        last_message_type=row["last_message_type"],
        last_message_time=load_time(row["last_message_time"]) or datetime.fromtimestamp(0),
    )


def _row_to_message(row: sqlite3.Row) -> ChatMessage:
    try:
        content_type = MessageContentType(row["content_type"])
    except ValueError:
        content_type = MessageContentType.MIXED
    try:
        sender_role = SenderRole(row["sender_role"])
    except ValueError:
        sender_role = SenderRole.CONTACT
    return ChatMessage(
        message_id=row["message_id"],
        session_id=row["session_id"],
        sender_name=row["sender_name"],
        sender_role=sender_role,
        content=row["content"],
        content_type=content_type,
        timestamp=load_time(row["timestamp"]),
        reply_to=row["reply_to"],
        raw_content=row["raw_content"],
    )
