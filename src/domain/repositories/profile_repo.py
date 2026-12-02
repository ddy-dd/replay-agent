# src/domain/repositories/profile_repo.py
"""画像仓储接口 —— 事实层 + 画像层两张账。

- 事实层：`Fact` 只追加，是唯一证据；`ConversationEpisode` 的分析进度也记在这里，
  它保证"同一段对话只分析一次"（幂等 + 可中断续跑）。
- 画像层：`ContactProfile` / `UserProfile` 每次渲染存一份**版本快照**，
  画像写歪了可以回滚、可以对比，证据永远不会被覆盖。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.fact import Fact, FactSubject
from src.domain.entities.user_profile import UserProfile


@dataclass(frozen=True)
class ExtractResponse:
    """**抽某一段对话时，模型原样吐出来的那段 json**（存在那一段自己的记录上）。

    它不是一份新的账：`profile_episode` 本来就是"这个人分析过哪几段"那张表、
    一段一行，这里只是把"当时吐的是什么"也记在同一行上（复用那张表，不另立一套）。

    用途只有一件：下一段抽事实时把它塞进 prompt 当上下文。一段对话的切口是
    30 分钟的静默，同一件事常被切成两段，光看当前这段看不出"这事是从上面接过来的"。
    """

    episode_id: str = ""
    ended_at: datetime | None = None    # 这段对话结束的时间（排序和"只看之前"都按它）
    response: str = ""                  # 模型原样吐的那段
    model: str = ""


@dataclass(frozen=True)
class FactEvidence:
    """一条事实的原文从哪来 —— **两种，别混**：

    - `picked=True`：抽取那一步**指名**了就是这几条（`profile_fact.quote_ids`）。
      拿去的就是它们，一条不砍。
    - `picked=False`：只有"这段对话我都读过"的那一批（`evidence_ids`），
      要从里面挑（挑法在用工具那层）。
    """

    message_ids: tuple[str, ...] = ()
    picked: bool = False


@dataclass(frozen=True)
class AnalyzedEvidence:
    """已分析片段覆盖了多少条消息、哪一段时间 —— **画像真正的证据范围**。

    和"这个聊天一共多少条"是两件事，别混：事实只可能从已分析的片段里来。
    只分析了 3 个片段、46 条消息时，那张卡就是一版只读了 46 条消息的卡 ——
    报告里写"证据 10848 条消息"会让它看起来读过整个聊天（实测踩过这个坑）。
    """

    messages: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None


@dataclass(frozen=True)
class AnalyzedSpan:
    """一条"这段对话分析过了"的记录，连同它当时覆盖的区间。

    记的不只是 episode_id，还有 **条数 + 起止时间**，因为 episode_id 是会变的：
    它锚在片段的**首条消息的时间**上（见 conversation_chunker），而补进一条更早的
    消息就会把锚点往左拽。所以"分析过没有"不能只问 id 对不对得上，还得看
    是不是**同一段对话**。
    """

    episode_id: str
    start: datetime | None = None
    end: datetime | None = None
    message_count: int = 0
    # 当时分析的那版正文的指纹（见 `ConversationEpisode.content_fingerprint`）。
    # 旧库里没这一列时读出来是空串 —— **空串表示"不知道"**，仍按老规矩认，
    # 不能因为它就把历史片段全部重抽一遍（那是真花钱的）。
    content_hash: str = ""

    def covers_same_talk(self, episode: ConversationEpisode) -> bool:
        """这个片段是不是"同一段对话、但**分析过的那版**已经旧了"（要顶掉重来）。

        三种要重来：
        - 锚点一样、条数变了 —— 这段对话被补进了消息（或拿掉了）；
        - 锚点一样、条数一样，但**正文变了** —— 语音转写后补就是这种：首条消息
          的时间没动、条数没动，模型当时只看到「[语音]」，这段内容其实没被读过；
        - 锚点不一样、但时间区间有重叠 —— 往左补进更早的消息后，锚点跟着
          首条消息挪了位，名字换了、其实是同一段。

        什么算"没动过"：锚点、条数一样，且**记录的指纹跟现在一致**（旧记录没有
        指纹时只能沿用老判断，不去猜）。
        """
        if self.episode_id == episode.episode_id:
            if self.message_count != len(episode.messages):
                return True
            return bool(self.content_hash) and self.content_hash != episode.content_fingerprint()
        if self.start is None or self.end is None:
            return False
        return self.start <= episode.end and episode.start <= self.end


@dataclass(frozen=True)
class EpisodeAnalysisWrite:
    """一个片段的分析结果落库时，到底写了什么。

    `facts_forgotten` 是**真的删掉了几条事实**（不是删了几个片段）——
    日志里说"顶掉 N 条"，数的就该是事实。
    """

    facts_saved: int = 0
    facts_forgotten: int = 0


@dataclass(frozen=True)
class ProfileVersionRef:
    """画像历史上的一版（只有"哪一版、什么时候更新的"）。

    后台管理要的是先列出一串版本让人挑，挑完再 `get_contact_profile_version`
    取那一版的全文 —— 版本一多，把每版整块 JSON 都读出来解码就白费了。
    """

    version: int
    updated_at: datetime | None = None
    # 这一版踩在几条事实上（分析链路那一页要显示它）。**列表里一起带回来** ——
    # 以前链路上逐版取整份画像就为了这一个数，版本一多就是 N+1 次查询 + 解码。
    evidence_facts: int = 0


@dataclass(frozen=True)
class EpisodeRun:
    """一次"这段对话分析过了"的记录 —— 分析链路的原始刻度。

    每分析一个片段就留一条：分析了哪段（`first_at`~`last_at`）、多少条消息、
    抽出几条事实、什么时候分析的、用的哪个模型。**事实和画像版本都是从这里
    长出来的**，所以时间线上把它们摆在一起，才看得出"这一版为什么变成这样"。
    """

    episode_id: str
    message_count: int = 0
    fact_count: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    analyzed_at: datetime | None = None
    model: str = ""


class ProfileRepository(ABC):
    # ---- 事实层 ----

    @abstractmethod
    def save_facts(self, facts: Sequence[Fact]) -> int:
        """按 fact_id 追加事实（重复的直接忽略），返回新增条数。"""

    @abstractmethod
    def list_facts(
        self,
        session_id: str | None = None,
        *,
        subjects: Sequence[FactSubject] | None = None,
        limit: int = 0,
        newest_first: bool = True,
        before: datetime | None = None,
    ) -> list[Fact]:
        """取事实；limit<=0 表示不限。session_id 为 None 时取所有会话。

        `before` 是**评测回放**用的历史口径：只要 `observed_at` 早于这个时刻的事实。
        不给就是现在（全部事实）。
        """

    @abstractmethod
    def count_facts(
        self, session_id: str | None = None, *, before: datetime | None = None
    ) -> int:
        """事实条数（`before` 的含意见 `list_facts`）。"""

    @abstractmethod
    def existing_fact_ids(self, session_id: str) -> set[str]:
        """这个会话里**现在还在库里**的 fact_id。

        向量索引是手动灌的一步，会比事实旧：删掉的片段/重抽顶掉的事实，
        索引里可能还留着。召回时拿它过滤，别把已经不存在的事说给模型。
        """

    @abstractmethod
    def evidence_of(self, fact_ids: Sequence[str]) -> dict[str, FactEvidence]:
        """这几条事实各自对应哪几条消息（`fact_id` -> `FactEvidence`）。

        **抽取时指名的那几条优先**（`quote_ids`，`picked=True`），没有就退回整批
        `evidence_ids`（`picked=False`）。取不到的 fact_id 不出现在结果里 —— 不猜。
        """

    # ---- 片段分析进度 ----

    @abstractmethod
    def list_extract_responses(
        self, session_id: str, *, before: datetime | None = None, limit: int = 3
    ) -> list[ExtractResponse]:
        """这个人**最近几段**抽出来的原文，按时间正序。

        `before` 传**这一段自己的开始时间**：只往里带发生在这段之前的那些 ——
        否则重抽一段旧对话时，会把后面的内容当上下文喂进去（那是未来）。
        没记过的（空 response）不出现。
        """

    @abstractmethod
    def clear_extract_responses(self, session_id: str) -> int:
        """一轮抽完就抹掉这一列（**那几行"这段分析过了"的记录照旧留着**）。

        返回抹了几段。别删行：那些行是分析进度，删了会被当成"没看过"，下轮重抽。
        """

    @abstractmethod
    def analyzed_spans(self, session_id: str) -> list[AnalyzedSpan]:
        """该会话里已分析的片段，连同当时覆盖的区间与条数。

        比 id 集合多出来的那部分是用来认"同一段对话换了名字"的（见 `AnalyzedSpan`）——
        只看 id 的话，往片段前面补进一条更早的消息就会被当成一段全新的对话，
        同一批内容再抽一遍，结论以新 fact_id 重复入库、支撑度虚高。
        """

    @abstractmethod
    def save_episode_analysis(
        self,
        episode: ConversationEpisode,
        facts: Sequence[Fact],
        *,
        stale_episode_ids: Sequence[str],
        model: str,
        response: str = "",
    ) -> EpisodeAnalysisWrite:
        """把一个片段的结果作为**一个事务**落库：顶掉旧片段、写新事实、记进度。

        `response` 是模型原样吐的那段（见 `ExtractResponse`）—— 跟这一行一起写，
        分开写万一中间挂了就少一段记忆。

        这三步必须同生共死。分成三个事务时，进程在中间被杀、或另一个进程
        同时刷新同一个人，会留下"片段没标记（下轮重抽）+ 旧事实已删"这种
        半截状态 —— 重抽只要措辞变一点，`fact_id` 就不同，重复事实会永久留下。
        """

    @abstractmethod
    def count_episodes(self, session_id: str) -> int:
        """已分析的片段数。"""

    @abstractmethod
    def analyzed_evidence(self, session_id: str) -> AnalyzedEvidence:
        """已分析片段覆盖的消息数与时间范围（画像的证据，不是整个聊天）。"""

    @abstractmethod
    def list_analyzed_episodes(self, session_id: str, *, limit: int = 200) -> list[EpisodeRun]:
        """该会话分析过的片段，**最近分析的排在前面**（后台管理的时间线）。"""

    # ---- 画像层 ----

    @abstractmethod
    def save_contact_profile(self, profile: ContactProfile, *, auto: bool = False) -> int:
        """保存并追加版本快照，返回新版本号。

        `auto=True` 表示这版是**定时任务**渲的：除了 `updated_at`，还要推进
        `auto_rendered_at`（周节奏的锚点）。手动刷新传 False —— 手动刷几次，
        不该把"满 7 天才重写"推到一周以后。
        """

    @abstractmethod
    def auto_render_anchor(self, session_id: str) -> datetime | None:
        """上一次**定时任务**给这个人渲卡的时间；只被手动渲过 / 读不到时返回 None。

        None 是"不知道"，调用方据此退回 `updated_at` 的口径 —— 不能当成
        "从没渲过"（那会让刚手动渲完的卡紧接着又渲一次）。
        """

    @abstractmethod
    def get_contact_profile(
        self, session_id: str, *, before: datetime | None = None
    ) -> ContactProfile | None:
        """取某个联系人的最新画像。

        `before` 是评测回放用的历史口径：取**那个时刻之前最后落库的一版**。
        那时候还没有画像就返回 None —— **不退到最新版**，否则回放会把"后来才知道
        的事"当材料喂给模型，分数虚高且看不出来。
        """

    @abstractmethod
    def get_contact_profile_version(self, session_id: str, version: int) -> ContactProfile | None:
        """取某个历史版本（画像是快照，可以回滚、可以对比新旧差异）。"""

    @abstractmethod
    def list_contact_profiles(self, limit: int = 20) -> list[ContactProfile]:
        """按更新时间倒序列出画像，用于列表查看。`limit<=0` 表示不限。"""

    @abstractmethod
    def list_contact_profile_versions(
        self, session_id: str, *, limit: int = 50
    ) -> list[ProfileVersionRef]:
        """某个联系人的历史版本，**最新的一版排在前面**。"""

    @abstractmethod
    def save_user_profile(self, profile: UserProfile, *, auto: bool = False) -> int:
        """保存用户画像并追加版本快照，返回新版本号（`auto` 同 `save_contact_profile`）。

        30 天那一档也只认 `auto=True` 的渲染：手动 `profile_cli refresh` 也会渲这张卡，
        让它重置闸门的话，手动跑几次就再也到不了 30 天了。
        """

    @abstractmethod
    def user_auto_render_anchor(self) -> datetime | None:
        """上一次**定时任务**渲我的画像的时间（口径见 `auto_render_anchor`）。"""

    @abstractmethod
    def get_user_profile(self, *, before: datetime | None = None) -> UserProfile | None:
        """取最新的用户画像（`before` 的含意见 `get_contact_profile`）。"""

    # ---- 待重渲标记 ----
    #
    # "这一轮抽到了新事实，但关系卡还没到 7 天、先攒着"这件事必须落库。
    # 只靠"本轮 facts_changed"判断的话，攒着的那批事实会在下一个 7 天
    # 恰好没有新事实时被永远饿死（见 2026-10-19 的 render starvation）。

    @abstractmethod
    def render_pending_since(self, session_id: str) -> datetime | None:
        """这个联系人从什么时候起有"已入库但还没进卡"的事实；没有返回 None。"""

    @abstractmethod
    def mark_render_pending(self, session_id: str, *, at: datetime) -> None:
        """记下"有事实等着渲染"。已经有标记时不覆盖，保留最早那次。"""

    @abstractmethod
    def clear_render_pending(self, session_id: str) -> None:
        """卡已经把攒着的事实吸收进去了 —— 清掉标记。"""
