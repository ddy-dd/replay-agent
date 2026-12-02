# src/infrastructure/persistence/profile_repo_impl.py
"""SQLite 版画像仓储：事实层 + 片段进度 + 画像版本快照。

和 message_repo_impl 共用同一个库文件（WAL 模式下多连接互不阻塞）。

为什么画像正文存 JSON 而不是拆成列：画像的结构还会长（场景片段、态度、统计…），
拆列每次加字段都要迁移；而画像本身是"一次渲染的产物"，用 JSON 整块存 + 版本快照
最合适 —— 需要查询的部分（session_id / 版本 / 时间）才建列和索引。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from src.application.dtos.payloads import (
    profile_from_payload,
    profile_payload,
    user_from_payload,
    user_payload,
)
from src.application.dtos.serialization import (
    dump_time,
    load_time,
    now_text,
)

from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.fact import Fact, FactCategory, FactSubject
from src.domain.entities.user_profile import UserProfile
from src.domain.repositories.profile_repo import (
    AnalyzedEvidence,
    AnalyzedSpan,
    EpisodeAnalysisWrite,
    EpisodeRun,
    ExtractResponse,
    FactEvidence,
    ProfileRepository,
    ProfileVersionRef,
)
from src.domain.entities.scenes import parse_scene
from src.infrastructure.persistence.sqlite_support import table_exists

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_fact (
    fact_id        TEXT PRIMARY KEY,
    session_id     TEXT NOT NULL,
    episode_id     TEXT NOT NULL,
    subject        TEXT NOT NULL,
    category       TEXT NOT NULL,
    scene          TEXT NOT NULL,
    statement      TEXT NOT NULL,
    llm_confidence REAL NOT NULL DEFAULT 0,
    evidence_ids   TEXT NOT NULL DEFAULT '[]',
    quote_ids      TEXT NOT NULL DEFAULT '[]',
    observed_at    TEXT NOT NULL,
    extracted_at   TEXT NOT NULL,
    fact_key       TEXT NOT NULL,
    model          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_fact_session ON profile_fact (session_id);
CREATE INDEX IF NOT EXISTS idx_fact_key ON profile_fact (session_id, fact_key);

CREATE TABLE IF NOT EXISTS profile_episode (
    episode_id    TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    fact_count    INTEGER NOT NULL DEFAULT 0,
    first_at      TEXT,
    last_at       TEXT,
    analyzed_at   TEXT NOT NULL,
    model         TEXT NOT NULL DEFAULT '',
    content_hash  TEXT NOT NULL DEFAULT '',
    -- 抽这段时模型**原样吐出来的那段 json**：下一段抽事实时塞回 prompt 当上下文
    -- （同一件事常被 30 分钟的静默窗口切成两段）。一轮抽完清空，见 clear_extract_responses。
    extract_response TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_episode_session ON profile_episode (session_id);

CREATE TABLE IF NOT EXISTS contact_profile (
    session_id   TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    is_group     INTEGER NOT NULL DEFAULT 0,
    version      INTEGER NOT NULL DEFAULT 1,
    updated_at   TEXT NOT NULL,
    payload      TEXT NOT NULL,
    -- 上一次**定时任务**渲出来的时间（手动刷新不写这一列）。周节奏就按它算：
    -- 手动刷一次卡不该把"满 7 天才重写"的闸门重新计时。
    auto_rendered_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS contact_profile_version (
    session_id   TEXT NOT NULL,
    version      INTEGER NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    is_group     INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT NOT NULL,
    payload      TEXT NOT NULL,
    PRIMARY KEY (session_id, version)
);

CREATE TABLE IF NOT EXISTS user_profile (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    version    INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    payload    TEXT NOT NULL,
    -- 同 contact_profile.auto_rendered_at：30 天那一档也只认定时任务的渲染
    auto_rendered_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS user_profile_version (
    version    INTEGER PRIMARY KEY,
    updated_at TEXT NOT NULL,
    payload    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_render_pending (
    session_id    TEXT PRIMARY KEY,
    pending_since TEXT NOT NULL
);
"""

# 明确列出查询字段（不用 `SELECT *`）。`quote_ids` / `auto_rendered_at` 是后加的列，
# 老库（只读打开、没跑迁移）可能没有 —— 按 PRAGMA 探测结果决定要不要带。
_FACT_COLUMNS = (
    "fact_id, session_id, episode_id, subject, category, scene, statement, "
    "llm_confidence, evidence_ids, observed_at, extracted_at, fact_key, model"
)
_PROFILE_COLUMNS = "session_id, display_name, is_group, version, updated_at, payload"
_PROFILE_VERSION_COLUMNS = (
    "session_id, version, display_name, is_group, updated_at, payload"
)
_USER_COLUMNS = "id, version, updated_at, payload"
_USER_VERSION_COLUMNS = "version, updated_at, payload"


_FACT_INSERT = """INSERT OR IGNORE INTO profile_fact (
       fact_id, session_id, episode_id, subject, category, scene, statement,
       llm_confidence, evidence_ids, quote_ids, observed_at, extracted_at, fact_key, model
   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""


def _fact_rows(facts: Sequence[Fact]) -> list[tuple]:
    return [
        (
            f.fact_id, f.session_id, f.episode_id, f.subject.value, f.category.value,
            f.scene.value, f.statement, f.llm_confidence,
            json.dumps(list(f.evidence_ids), ensure_ascii=False),
            json.dumps(list(f.quote_ids), ensure_ascii=False),
            dump_time(f.observed_at), dump_time(f.extracted_at), f.fact_key, f.model,
        )
        for f in facts
    ]


class SqliteProfileRepository(ProfileRepository):
    """画像仓储（和消息库共用一个 SQLite 文件）。"""

    def __init__(self, db_path: str | Path = "data/reply_agent.db", *, readonly: bool = False) -> None:
        self._path = Path(db_path).expanduser()
        if readonly:
            # 后台管理用它开库：只读连接不会建表、不会建文件，也不会打断正在跑的那轮任务。
            # **打不开就报错**，不悄悄降级成可写（否则"只读"只是句声明）。
            # 跨线程那条限制在这里没用：服务在自己的线程里跑，而只读连接写不坏东西。
            self._conn = sqlite3.connect(
                f"file:{self._path}?mode=ro", uri=True, check_same_thread=False
            )
        else:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._path)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        self._conn.row_factory = sqlite3.Row
        if not readonly:
            self._migrate()
        # 旧库（后台只读打开时没法迁移）没有这一列：读出来当空串。
        # **空串是"不知道"，不是"正文变了"** —— 见 AnalyzedSpan.covers_same_talk。
        self._episode_has_hash = "content_hash" in {
            row[1] for row in self._conn.execute("PRAGMA table_info(profile_episode)")
        }
        # 同上：只读打开的老库可能还没有这一列（那是"没记过"，不是"记的是空"）。
        self._episode_has_response = "extract_response" in {
            row[1] for row in self._conn.execute("PRAGMA table_info(profile_episode)")
        }
        # 同上：只读打开的老库可能还没这一列（那是"抽取时没指名"，不是"没有原文"）。
        self._fact_has_quotes = "quote_ids" in {
            row[1] for row in self._conn.execute("PRAGMA table_info(profile_fact)")
        }
        # `auto_rendered_at` 也只在能迁移的库里一定有；只读老库没有时按"不知道"处理，
        # 所以查询前先看 PRAGMA —— 不能写死进 SELECT，否则老库直接报 no such column。
        self._contact_has_auto = "auto_rendered_at" in {
            row[1] for row in self._conn.execute("PRAGMA table_info(contact_profile)")
        }
        self._user_has_auto = "auto_rendered_at" in {
            row[1] for row in self._conn.execute("PRAGMA table_info(user_profile)")
        }

    def _migrate(self) -> None:
        """老库补列。`CREATE TABLE IF NOT EXISTS` 只建新表，不会给已有表加列。"""
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(profile_episode)")
        }
        if "content_hash" not in columns:
            self._conn.execute(
                "ALTER TABLE profile_episode ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''"
            )
            self._conn.commit()
        if "extract_response" not in columns:
            # 老库没有"抽这段时模型吐的那段" —— 空串 = 没记过，当上下文那块就不摆了。
            self._conn.execute(
                "ALTER TABLE profile_episode ADD COLUMN extract_response TEXT NOT NULL DEFAULT ''"
            )
            self._conn.commit()
        fact_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(profile_fact)")
        }
        if "quote_ids" not in fact_columns:
            # 老事实没有"抽取时指名的那几条消息" —— 留空数组，检索那边退回整批
            # `evidence_ids` 现挑（见 `evidence_of`）。**不猜**：空就是"没说"。
            self._conn.execute(
                "ALTER TABLE profile_fact ADD COLUMN quote_ids TEXT NOT NULL DEFAULT '[]'"
            )
            self._conn.commit()
        # 周节奏的锚点：**上一次定时任务渲染**的时间（手动刷新不写它）。
        # 老库补这一列之后要回填 —— 直接拿 updated_at 当锚点是错的，理由见
        # `_backfill_auto_rendered_at`。
        for table in ("contact_profile", "user_profile"):
            columns = {
                row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")
            }
            if "auto_rendered_at" not in columns:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN auto_rendered_at TEXT NOT NULL DEFAULT ''"
                )
                self._conn.commit()
                self._backfill_auto_rendered_at(table)

    def _backfill_auto_rendered_at(self, table: str) -> None:
        """老库补列时的一次性回填：锚点 = 最近一版**不是手动刷新写的**版本的时间。

        为什么不能直接拿 `updated_at`：2026-10-23 12:53 手动 `profile_cli refresh`
        给「小林」写了 v8，拿那一刻当锚点，周节奏就被推到 10-30 ——
        这一周攒下的 53 条事实全进不了卡（2026-10-26 用户问的正是这件事）。

        "哪几版是手动写的"能从 `job_run` 认出来：`profile_cli` 每跑一次都留一行
        `kind='profile'`，版本时间是**秒**精度、流水是毫秒，落在窗口里的就是手动那版。
        没有流水表的库（测试里单独开的画像库）就整段跳过 —— 这时所有版本都当自动，
        调用方会退回 `updated_at` 口径（`auto_render_anchor` 读不到就返回 None）。
        """
        if not self._has_table("job_run"):
            return
        if table == "contact_profile":
            # 这个人自己的版本里，排除掉落在手动刷新窗口中的那些
            self._conn.execute(
                """UPDATE contact_profile SET auto_rendered_at = COALESCE((
                       SELECT MAX(v.updated_at) FROM contact_profile_version v
                        WHERE v.session_id = contact_profile.session_id
                          AND NOT EXISTS (
                              SELECT 1 FROM job_run j
                               WHERE j.kind = 'profile'
                                 AND v.updated_at BETWEEN j.started_at
                                     AND COALESCE(j.finished_at, j.started_at)
                          )
                   ), '')
                   WHERE auto_rendered_at = ''"""
            )
        else:
            self._conn.execute(
                """UPDATE user_profile SET auto_rendered_at = COALESCE((
                       SELECT MAX(v.updated_at) FROM user_profile_version v
                        WHERE NOT EXISTS (
                              SELECT 1 FROM job_run j
                               WHERE j.kind = 'profile'
                                 AND v.updated_at BETWEEN j.started_at
                                     AND COALESCE(j.finished_at, j.started_at)
                          )
                   ), '')
                   WHERE id = 1 AND auto_rendered_at = ''"""
            )
        self._conn.commit()

    def _has_table(self, name: str) -> bool:
        return table_exists(self._conn, name)

    @property
    def db_path(self) -> Path:
        return self._path

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SqliteProfileRepository":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ---- 事实层 ----

    def save_facts(self, facts: Sequence[Fact]) -> int:
        rows = _fact_rows(facts)
        if not rows:
            return 0
        before = self._conn.total_changes
        with self._conn:
            self._conn.executemany(_FACT_INSERT, rows)
        return self._conn.total_changes - before

    def list_facts(
        self,
        session_id: str | None = None,
        *,
        subjects: Sequence[FactSubject] | None = None,
        limit: int = 0,
        newest_first: bool = True,
        before: datetime | None = None,
    ) -> list[Fact]:
        fact_columns = _FACT_COLUMNS + (", quote_ids" if self._fact_has_quotes else "")
        sql = f"SELECT {fact_columns} FROM profile_fact"
        clauses, params = [], []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if subjects:
            placeholders = ",".join("?" for _ in subjects)
            clauses.append(f"subject IN ({placeholders})")
            params.extend(s.value for s in subjects)
        if before is not None:
            # 回放口径：那段对话**发生之前**的事才算数。同一秒里的也挡掉 ——
            # 宁可少一条，也不能把答案里的话漏成"当时就知道"。
            clauses.append("observed_at < ?")
            params.append(dump_time(before))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY observed_at {'DESC' if newest_first else 'ASC'}, fact_id"
        if limit > 0:
            sql += " LIMIT ?"
            params.append(limit)
        return [_row_to_fact(row) for row in self._conn.execute(sql, params)]

    def count_facts(
        self, session_id: str | None = None, *, before: datetime | None = None
    ) -> int:
        sql = "SELECT COUNT(*) AS n FROM profile_fact"
        clauses, params = [], []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if before is not None:
            clauses.append("observed_at < ?")
            params.append(dump_time(before))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self._conn.execute(sql, params).fetchone()["n"])

    def existing_fact_ids(self, session_id: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT fact_id FROM profile_fact WHERE session_id = ?", (session_id,)
        )
        return {row["fact_id"] for row in rows}

    def evidence_of(self, fact_ids: Sequence[str]) -> dict[str, FactEvidence]:
        ids = [fact_id for fact_id in fact_ids if fact_id]
        if not ids:
            return {}
        # 后台可能是"还没迁移过的老库"（只读打开，加不了列）—— 那就退回整批证据。
        column = "quote_ids" if self._fact_has_quotes else "'[]' AS quote_ids"
        placeholders = ",".join("?" for _ in ids)
        sql = (
            f"SELECT fact_id, evidence_ids, {column} FROM profile_fact "
            f"WHERE fact_id IN ({placeholders})"
        )
        out: dict[str, FactEvidence] = {}
        for row in self._conn.execute(sql, ids):
            picked = _parse_ids(row["quote_ids"])
            out[str(row["fact_id"])] = FactEvidence(
                message_ids=picked or _parse_ids(row["evidence_ids"]),
                picked=bool(picked),
            )
        return out

    # ---- 片段进度 ----

    def list_extract_responses(
        self, session_id: str, *, before: datetime | None = None, limit: int = 3
    ) -> list[ExtractResponse]:
        if limit <= 0:
            return []
        column = "extract_response" if self._episode_has_response else "'' AS extract_response"
        sql = (
            f"SELECT episode_id, last_at, model, {column} FROM profile_episode "
            "WHERE session_id = ? AND extract_response != ''"
        )
        params: list[object] = [session_id]
        if before is not None:
            # 只带**这一段开始之前**的那些：重抽旧对话时不能把后面的内容当上下文
            sql += " AND last_at < ?"
            params.append(dump_time(before))
        sql += " ORDER BY last_at DESC, episode_id DESC LIMIT ?"
        params.append(limit)
        rows = list(self._conn.execute(sql, params))
        # 取的是"最近 limit 段"，摆出来要**按时间正序**（读着才像往下接着看）
        rows.reverse()
        return [
            ExtractResponse(
                episode_id=str(row["episode_id"]),
                ended_at=load_time(row["last_at"]),
                response=str(row["extract_response"]),
                model=str(row["model"] or ""),
            )
            for row in rows
            if str(row["extract_response"]).strip()
        ]

    def clear_extract_responses(self, session_id: str) -> int:
        """一轮抽完就抹掉（**只抹这一列**，那几行"这段分析过了"的记录照旧留着）。"""
        if not self._episode_has_response:
            return 0
        before = self._conn.total_changes
        with self._conn:
            self._conn.execute(
                "UPDATE profile_episode SET extract_response = '' "
                "WHERE session_id = ? AND extract_response != ''",
                (session_id,),
            )
        return self._conn.total_changes - before

    def analyzed_spans(self, session_id: str) -> list[AnalyzedSpan]:
        hash_col = "content_hash" if self._episode_has_hash else "'' AS content_hash"
        rows = self._conn.execute(
            "SELECT episode_id, first_at, last_at, message_count, "
            f"{hash_col} FROM profile_episode WHERE session_id = ?",
            (session_id,),
        )
        return [
            AnalyzedSpan(
                episode_id=row["episode_id"],
                start=load_time(row["first_at"]),
                end=load_time(row["last_at"]),
                message_count=int(row["message_count"] or 0),
                content_hash=row["content_hash"] or "",
            )
            for row in rows
        ]

    def save_episode_analysis(
        self,
        episode: ConversationEpisode,
        facts: Sequence[Fact],
        *,
        stale_episode_ids: Sequence[str],
        model: str,
        response: str = "",
    ) -> EpisodeAnalysisWrite:
        rows = _fact_rows(facts)
        forgotten = 0
        with self._conn:
            # 先清旧片段（连同它抽出的事实），再写新的，最后记进度 ——
            # 全在同一个事务里：要么这三步都成，要么一步都不算。
            for episode_id in dict.fromkeys(stale_episode_ids):
                cursor = self._conn.execute(
                    "DELETE FROM profile_fact WHERE episode_id = ?", (episode_id,)
                )
                forgotten += cursor.rowcount
                self._conn.execute(
                    "DELETE FROM profile_episode WHERE episode_id = ?", (episode_id,)
                )
            mark = self._conn.total_changes
            if rows:
                self._conn.executemany(_FACT_INSERT, rows)
            saved = self._conn.total_changes - mark
            # `extract_response` 跟这一行一起写：它是"这段对话抽出来的是什么"，
            # 下一段抽事实时要拿它当上下文 —— 分开写万一中间挂了就少一段记忆。
            response_col = ", extract_response" if self._episode_has_response else ""
            response_value = ", ?" if self._episode_has_response else ""
            values: tuple = (
                episode.episode_id, episode.session_id, len(episode.messages),
                len(facts), dump_time(episode.start), dump_time(episode.end),
                now_text(), model, episode.content_fingerprint(),
            )
            if self._episode_has_response:
                values += (response,)
            self._conn.execute(
                f"""INSERT OR REPLACE INTO profile_episode (
                       episode_id, session_id, message_count, fact_count,
                       first_at, last_at, analyzed_at, model, content_hash{response_col}
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?{response_value})""",
                values,
            )
        return EpisodeAnalysisWrite(facts_saved=saved, facts_forgotten=forgotten)

    def forget_episode(self, episode_id: str) -> int:
        before = self._conn.total_changes
        with self._conn:
            self._conn.execute("DELETE FROM profile_fact WHERE episode_id = ?", (episode_id,))
            self._conn.execute("DELETE FROM profile_episode WHERE episode_id = ?", (episode_id,))
        return self._conn.total_changes - before

    def count_episodes(self, session_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM profile_episode WHERE session_id = ?", (session_id,)
        ).fetchone()
        return int(row["n"])

    def analyzed_evidence(self, session_id: str) -> AnalyzedEvidence:
        # 一条 SQL 就把证据范围问清楚：条数用 SUM(message_count)（存的是**当时**
        # 那个片段里的条数），时间用 MIN(first_at)/MAX(last_at)。
        row = self._conn.execute(
            "SELECT COALESCE(SUM(message_count), 0) AS n,"
            "       MIN(first_at) AS first_at, MAX(last_at) AS last_at"
            "  FROM profile_episode WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return AnalyzedEvidence(
            messages=int(row["n"] or 0),
            first_at=load_time(row["first_at"]),
            last_at=load_time(row["last_at"]),
        )

    def list_analyzed_episodes(self, session_id: str, *, limit: int = 200) -> list[EpisodeRun]:
        rows = self._conn.execute(
            "SELECT episode_id, message_count, fact_count, first_at, last_at, analyzed_at, model"
            "  FROM profile_episode WHERE session_id = ?"
            " ORDER BY analyzed_at DESC, episode_id DESC LIMIT ?",
            (session_id, limit),
        )
        return [
            EpisodeRun(
                episode_id=row["episode_id"],
                message_count=int(row["message_count"] or 0),
                fact_count=int(row["fact_count"] or 0),
                first_at=load_time(row["first_at"]),
                last_at=load_time(row["last_at"]),
                analyzed_at=load_time(row["analyzed_at"]),
                model=row["model"] or "",
            )
            for row in rows
        ]

    # ---- 画像层 ----

    def save_contact_profile(self, profile: ContactProfile, *, auto: bool = False) -> int:
        """存一版卡。`auto=True` 表示这是**定时任务**渲的，顺手推进周节奏的锚点。

        手动刷新传 `auto=False`：卡照样落一版、`updated_at` 照样走，只是
        `auto_rendered_at` 不动 —— 手动围着一个人刷几次，不该把"满 7 天才重写"
        推到一周以后（2026-10-26 的问题）。
        """
        now = now_text()
        payload = json.dumps(profile_payload(profile), ensure_ascii=False)
        auto_at = now if auto else None
        with self._conn:
            # **版本号在写的那条语句里算**（INSERT ... SELECT MAX+1 ... RETURNING），
            # 不是先 SELECT MAX 再 INSERT：两个写入方（比如定时任务和手动 refresh）
            # 同时读会读到同一个 MAX，后写的把先写的版本顶掉 —— 版本历史里少一版，
            # 而且没有任何报错。单条语句拿 SQLite 的写锁，天然排队。
            row = self._conn.execute(
                """INSERT INTO contact_profile_version
                       (session_id, version, display_name, is_group, updated_at, payload)
                   SELECT ?, COALESCE(MAX(version), 0) + 1, ?, ?, ?, ?
                     FROM contact_profile_version WHERE session_id = ?
                   RETURNING version""",
                (profile.session_id, profile.display_name, int(profile.is_group),
                 now, payload, profile.session_id),
            ).fetchone()
            version = int(row["version"])
            self._conn.execute(
                """INSERT INTO contact_profile
                       (session_id, display_name, is_group, version, updated_at, payload,
                        auto_rendered_at)
                   VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, ''))
                   ON CONFLICT(session_id) DO UPDATE SET
                       display_name = excluded.display_name,
                       is_group     = excluded.is_group,
                       version      = excluded.version,
                       updated_at   = excluded.updated_at,
                       payload      = excluded.payload,
                       auto_rendered_at = COALESCE(?, contact_profile.auto_rendered_at)""",
                (profile.session_id, profile.display_name, int(profile.is_group),
                 version, now, payload, auto_at, auto_at),
            )
        return version

    def auto_render_anchor(self, session_id: str) -> datetime | None:
        """上一次**定时任务**给这个人渲卡的时间；手动刷新写的版本不算。

        读不到（老库还没这一列、或者这个人只被手动渲过）就返回 None ——
        调用方退回 `updated_at` 的口径，别把"不知道"当成"从没渲过"。
        """
        if not self._contact_has_auto:
            return None
        row = self._conn.execute(
            "SELECT auto_rendered_at FROM contact_profile WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        return load_time(row["auto_rendered_at"])

    def get_contact_profile(
        self, session_id: str, *, before: datetime | None = None
    ) -> ContactProfile | None:
        if before is not None:
            # 回放：取**那一刻之前最后落库的一版**。那时候还没有就返回 None，
            # 绝不退到最新版 —— 那版是拿"后来发生的事"渲染的。
            row = self._conn.execute(
                f"SELECT {_PROFILE_VERSION_COLUMNS} FROM contact_profile_version"
                " WHERE session_id = ? AND updated_at < ?"
                " ORDER BY version DESC LIMIT 1",
                (session_id, dump_time(before)),
            ).fetchone()
            return _row_to_profile(row) if row else None
        row = self._conn.execute(
            f"SELECT {_PROFILE_COLUMNS} FROM contact_profile WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        return _row_to_profile(row)

    def list_contact_profiles(self, limit: int = 20) -> list[ContactProfile]:
        sql = f"SELECT {_PROFILE_COLUMNS} FROM contact_profile ORDER BY updated_at DESC"
        params: tuple = ()
        if limit > 0:              # 跟别处一致：limit<=0 表示不限
            sql += " LIMIT ?"
            params = (limit,)
        rows = self._conn.execute(sql, params)
        # 坏一行的跳过，别让整页 500
        return [profile for row in rows if (profile := _row_to_profile(row)) is not None]

    def list_contact_profile_versions(
        self, session_id: str, *, limit: int = 50
    ) -> list[ProfileVersionRef]:
        rows = self._conn.execute(
            "SELECT version, updated_at,"
            "       CAST(json_extract(payload, '$.evidence.facts') AS INTEGER) AS facts"
            " FROM contact_profile_version"
            " WHERE session_id = ? ORDER BY version DESC LIMIT ?",
            (session_id, limit),
        )
        return [
            ProfileVersionRef(
                version=int(row["version"]),
                updated_at=load_time(row["updated_at"]),
                evidence_facts=int(row["facts"] or 0),
            )
            for row in rows
        ]

    def get_contact_profile_version(self, session_id: str, version: int) -> ContactProfile | None:
        row = self._conn.execute(
            f"SELECT {_PROFILE_VERSION_COLUMNS} FROM contact_profile_version"
            " WHERE session_id = ? AND version = ?",
            (session_id, version),
        ).fetchone()
        return _row_to_profile(row) if row else None

    def save_user_profile(self, profile: UserProfile, *, auto: bool = False) -> int:
        """同 `save_contact_profile` 的 `auto`：只有定时任务的渲染推进 30 天的锚点。"""
        now = now_text()
        payload = json.dumps(user_payload(profile), ensure_ascii=False)
        auto_at = now if auto else None
        with self._conn:
            # 版本号在单条 INSERT ... SELECT MAX+1 里算（理由见 save_contact_profile）
            row = self._conn.execute(
                """INSERT INTO user_profile_version (version, updated_at, payload)
                   SELECT COALESCE(MAX(version), 0) + 1, ?, ? FROM user_profile_version
                   RETURNING version""",
                (now, payload),
            ).fetchone()
            version = int(row["version"])
            self._conn.execute(
                """INSERT INTO user_profile
                       (id, version, updated_at, payload, auto_rendered_at)
                   VALUES (1, ?, ?, ?, COALESCE(?, ''))
                   ON CONFLICT(id) DO UPDATE SET
                       version = excluded.version,
                       updated_at = excluded.updated_at,
                       payload = excluded.payload,
                       auto_rendered_at = COALESCE(?, user_profile.auto_rendered_at)""",
                (version, now, payload, auto_at, auto_at),
            )
        return version

    def user_auto_render_anchor(self) -> datetime | None:
        """上一次**定时任务**渲我的画像的时间（`auto_render_anchor` 的单行版）。"""
        if not self._user_has_auto:
            return None
        row = self._conn.execute(
            "SELECT auto_rendered_at FROM user_profile WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return load_time(row["auto_rendered_at"])

    def get_user_profile(self, *, before: datetime | None = None) -> UserProfile | None:
        if before is not None:
            row = self._conn.execute(
                f"SELECT {_USER_VERSION_COLUMNS} FROM user_profile_version"
                " WHERE updated_at < ? ORDER BY version DESC LIMIT 1",
                (dump_time(before),),
            ).fetchone()
            return _row_to_user(row) if row else None
        row = self._conn.execute(
            f"SELECT {_USER_COLUMNS} FROM user_profile WHERE id = 1"
        ).fetchone()
        if not row:
            return None
        return _row_to_user(row)

    # ---- 待重渲标记 ----

    def render_pending_since(self, session_id: str) -> datetime | None:
        row = self._conn.execute(
            "SELECT pending_since FROM profile_render_pending WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return load_time(row["pending_since"]) if row else None

    def mark_render_pending(self, session_id: str, *, at: datetime) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO profile_render_pending (session_id, pending_since)"
                " VALUES (?, ?)",
                (session_id, dump_time(at)),
            )

    def clear_render_pending(self, session_id: str) -> None:
        with self._conn:
            self._conn.execute(
                "DELETE FROM profile_render_pending WHERE session_id = ?", (session_id,)
            )


def _payload_of(row: sqlite3.Row) -> dict | None:
    """把 payload 解出来。**坏一行当没有**（跟 `job_run` 的 `_loads` 一个口径）：
    一行被手改坏 / 盘坏了，不该让整个联系人列表 500（2026-11-02 修）。
    """
    try:
        data = json.loads(row["payload"])
    except (TypeError, ValueError, KeyError):
        return None
    return data if isinstance(data, dict) else None


def _row_to_profile(row: sqlite3.Row) -> ContactProfile | None:
    """一行 → 一张关系卡。

    列上那五个（session_id / 名字 / 群 / 版本 / 时间）单独传 —— 它们不在 payload
    里：**要能单独查**（按版本翻、按名字排、按时间倒序）。payload 里只有画像正文。
    """
    data = _payload_of(row)
    if data is None:
        return None
    return profile_from_payload(
        data,
        session_id=row["session_id"],
        display_name=row["display_name"],
        is_group=bool(row["is_group"]),
        version=int(row["version"]),
        updated_at=load_time(row["updated_at"]),
    )


def _row_to_user(row: sqlite3.Row) -> UserProfile | None:
    data = _payload_of(row)
    if data is None:
        return None
    return user_from_payload(
        data,
        version=int(row["version"]),
        updated_at=load_time(row["updated_at"]),
    )


def _row_to_fact(row: sqlite3.Row) -> Fact:
    evidence = _parse_ids(row["evidence_ids"])
    # 老库（后台只读打开、还没迁移）没有这一列 —— 空元组 = "抽取时没指名"。
    quotes = _parse_ids(row["quote_ids"]) if "quote_ids" in row.keys() else ()
    try:
        subject = FactSubject(row["subject"])
    except ValueError:
        subject = FactSubject.CONTACT
    return Fact(
        fact_id=row["fact_id"],
        session_id=row["session_id"],
        episode_id=row["episode_id"],
        subject=subject,
        category=FactCategory.parse(row["category"]),
        scene=parse_scene(row["scene"]),
        statement=row["statement"],
        llm_confidence=float(row["llm_confidence"] or 0.0),
        evidence_ids=evidence,
        quote_ids=quotes,
        observed_at=load_time(row["observed_at"]),
        extracted_at=load_time(row["extracted_at"]),
        fact_key=row["fact_key"],
        model=row["model"] or "",
    )


def _parse_ids(value: object) -> tuple[str, ...]:
    """把存成一列的 id 数组读出来。读不出来就是空 —— 不猜。"""
    try:
        return tuple(str(item) for item in json.loads(str(value or "[]")))
    except (json.JSONDecodeError, TypeError):
        return ()
