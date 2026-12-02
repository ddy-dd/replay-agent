# src/application/use_cases/profile_refresh.py
"""画像刷新 —— 事实层 + 画像层的整套流水线。

一轮刷新的顺序（每步都可单独重跑，不会叠加出脏数据）：

    本地消息 --切片段--> 只取没分析过的片段 --抽事实--> 事实入库 + 记进度
                                                          |
                           事实归组 --(代码算权重)--> 渲染关系卡 --版本快照

四条不让它翻车的规矩：

1. **数字不进模型、模型不出数字**。权重、趋势、支撑度、置信度全部由
   `domain.services.profile_statistics` 算；模型返回的文字只往空槽里填。
2. **失败不记进度**。调用失败或返回不合法，这个片段就当"没分析过"，
   下轮重试 —— 不会因为一次失败永久丢一段历史。
3. **每轮有额度**。首次回填几千条历史不能一次打完，`max_episodes` 限制单轮
   模型调用数；**从最旧的往最新**读，让模型感受到这段关系从最初到现在的变化
   （见 `_select_batch`），欠账在结果里明说。
4. **画像以代码算的结构为准**。场景表、统计以权重表为准，模型多写的场景丢掉、
   没写的留空；模型引用了不存在的事实编号，那句话的置信度直接压到最低。
5. **新版卡在旧版卡上改，不是重写**。每次渲染都把上一版整个交给模型当底稿 ——
   事实是一点点攒的，卡也该一点点长，而不是每轮从零重新猜一遍。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from src.application.dtos.analyst_draft import SceneText, ToneDraft
from src.application.dtos.profile_result import (
    ContactRefreshResult,
    ProfileRefreshResult,
    UserRefreshResult,
)
from src.application.ports.llm_client import LlmError
from src.application.ports.profile_analyst import ProfileAnalyst
from src.application.use_cases.message_reader import read_all
from src.domain.entities.chat_message import ChatMessage, SenderRole
from src.domain.entities.chat_session import ChatSession
from src.domain.entities.contact_profile import (
    ContactProfile,
    ProfileStats,
    SceneFacet,
)
from src.domain.entities.contact_ref import ContactScope
from src.domain.entities.conversation_episode import ConversationEpisode
from src.domain.entities.fact import FactSubject
from src.domain.entities.scenes import Scene
from src.domain.entities.user_profile import RelationTone, UserProfile
from src.domain.repositories.message_repo import MessageRepository
from src.domain.repositories.profile_repo import AnalyzedSpan, ProfileRepository
from src.domain.services.analysis_scope import (
    DEFAULT_GROUP_POLICY,
    GroupAnalysisPolicy,
    analysis_scope,
    group_analysis_unavailable_reason,
)
from src.domain.services.conversation_chunker import split_episodes
from src.domain.services.profile_statistics import (
    SceneWeight,
    analyze_style,
    compute_scene_weights,
    group_facts,
    opaque_ratio,
    summarize_lengths,
    VOICE_POSITION_LIMIT,
    untranscribed_voices,
)

DEFAULT_MAX_EPISODES = 30     # 单个联系人单轮最多分析几个片段（控制花费）
# 刷新画像前，把最近这几天的消息**按时间区间**重拉一遍 —— 语音转写是后到的，
# 纯增量会被水位线挡在外面。为什么不是"重拉最近 300 条"：条数会随聊天频率飘
# （热的人 300 条只够两天，冷的人 300 条是三年），时间才不会。
# daily / 手动 refresh / 组合根三处共用这一个数，谁也别各写一份。
DEFAULT_RESYNC_DAYS = 7
OPAQUE_WARN_RATIO = 0.3       # 对方不可见消息超过这个比例就要提醒
# 抽事实时带**前面几段**的抽事实结果当上下文（一件事常被 30 分钟静默切成两段）。
# 3 段够接上话头了，再多就是白花 token。
MEMO_EPISODES = 3


class ProfileRefreshUseCase:
    """把聊天记录变成画像。"""

    def __init__(
        self,
        *,
        messages: MessageRepository,
        profiles: ProfileRepository,
        analyst: ProfileAnalyst,
        group_policy: GroupAnalysisPolicy = DEFAULT_GROUP_POLICY,
    ) -> None:
        self._messages = messages
        self._profiles = profiles
        self._analyst = analyst
        # 群聊按人分析的准入与预算。**现在恒为"关"** —— 见 analysis_scope.py。
        self._group_policy = group_policy

    # ------------------------------------------------------------ 单个联系人

    def refresh_contact(
        self,
        session_id: str,
        *,
        max_episodes: int = DEFAULT_MAX_EPISODES,
        force: bool = False,
        render_interval_days: int = 0,
        extract: bool = True,
        compose: bool = True,
        advance_anchor: bool | None = None,
        now: datetime | None = None,
    ) -> ContactRefreshResult:
        """刷新一个联系人的画像。force=True 时对选中的片段重抽事实（先删旧事实）。

        **2026-11-02 起重构分工**（用户定的）：

            抽事实   每天做（daily）              → `extract=True, compose=False`
            渲卡     每周做（weekly，见下）        → `extract=False, compose=True`
            手动刷新 两样都做（profile_cli）       → 两个都 True

        所以这里有三个开关：

        - `extract`：要不要挑片段、抽事实。daily 走 True；weekly 只渲，走 False。
        - `compose`：要不要写卡。**daily 走 False** —— 事实攒着，等 weekly 一起进卡。
          不渲的时候会把"有事实等着渲"记进 `profile_render_pending`（weekly 靠它找人）。
        - `advance_anchor`：这次渲的算不算"定时任务那一版"（推进 7 天锚点）。
          默认跟 `render_interval_days > 0` 一致；weekly 传 True。

        `render_interval_days` 只在 `extract=True`（daily/手动）那条路上有意义：
        0 表示事实一变就渲；>0 是"上一版不满 N 天先攒着"。weekly 那条路不按间隔卡。
        """
        now = now or datetime.now()
        session = self._messages.get_session(session_id)
        if session is None:
            return ContactRefreshResult(
                session_id=session_id,
                display_name=session_id,
                warnings=(f"本地没有会话 {session_id}，先跑一次 sync",),
            )

        messages = read_all(self._messages, session_id)
        closed, open_tail = split_episodes(
            messages, session_id=session_id, is_group=session.is_group, now=now
        )

        # 单向会话不做关系画像：只有一方在说话，根本不构成关系，抽事实纯属浪费。
        # （公众号/文件传输助手那类在**同步层**就被挡住了，这里兜的是"真人但没搭理过我"。）
        mine_count = sum(1 for m in messages if m.sender_role is SenderRole.USER)
        if not messages or mine_count == 0 or mine_count == len(messages):
            reason = (
                "本地还没有这个会话的消息" if not messages
                else "这个会话里我一句话都没说过，构不成关系" if mine_count == 0
                else "这个会话里只有我在发，对方没回过"
            )
            return ContactRefreshResult(
                session_id=session_id,
                display_name=session.display_name,
                is_group=session.is_group,
                messages_total=len(messages),
                skipped_reason=reason,
                warnings=(f"{reason}，跳过分析",),
            )

        # 群聊：分析对象应该是**群友**（群聊联系人）而不是群，按人拆这一块还没做。
        # 与其硬按一个"联系人"分析出一张混着好几个人的画像（看上去完整、其实是错的），
        # 不如明确跳过。路口见 domain/services/analysis_scope.py。
        if not self._group_policy.enabled and analysis_scope(session) is ContactScope.GROUP:
            reason = group_analysis_unavailable_reason()
            return ContactRefreshResult(
                session_id=session_id,
                display_name=session.display_name,
                is_group=True,
                messages_total=len(messages),
                skipped_reason=reason,
                warnings=(f"{reason}，跳过分析",),
            )

        analyzed = self._profiles.analyzed_spans(session_id)
        if extract:
            batch, remaining = self._select_batch(closed, analyzed, max_episodes, force)
        else:
            # **只渲不抽**（weekly）：挑片段、抽事实是 daily 的活，这里一条都不碰 ——
            # 但"还欠几个片段"照实报（它反映的是库里的欠账，不是这一轮干了多少）。
            known = {span.episode_id for span in analyzed}
            batch = ()
            remaining = len([e for e in closed if e.episode_id not in known])

        warnings: list[str] = []
        if open_tail is not None:
            warnings.append("最后一段对话还没结束（30 分钟静默窗口内），下轮再分析")
        # 模型写的一级场景里我们没认出来的原值（`parse_scene` 顺手收的）。
        # 攒起来是为了**优化词表**：认不出的都落到「其他」了，看不到就永远不知道该加什么。
        unknown_scenes: list[str] = []

        # ---- 抽事实 ----
        analyzed_count = failed = messages_analyzed = facts_saved = 0
        facts_forgotten = 0
        for episode in batch:
            try:
                # **带上前面几段的抽事实结果**（按 30 分钟静默切段，一件事常被切成
                # 两段）。只带**发生在这段之前**的：重抽一段旧对话时，后面的内容
                # 是"未来"，不能当上下文。
                draft = self._analyst.extract_facts(
                    episode, display_name=session.display_name, now=now,
                    unknown_scenes=unknown_scenes,
                    previous=self._profiles.list_extract_responses(
                        session_id, before=episode.start, limit=MEMO_EPISODES
                    ),
                )
            except LlmError as e:
                failed += 1
                warnings.append(f"片段 {episode.episode_id} 抽事实失败，下轮重试：{e}")
                continue
            # 抽完之后、写之前才清理旧账：抽取失败时旧事实还留着（否则一次超时
            # 就把攒了半天的结论删了）。要清的是**同一段对话的旧记录**，两种：
            #   - force：它自己（锚点一样的那份）；
            #   - 区间重叠：往左补进一条更早的消息后，锚点跟着首条消息挪了位、
            #     episode_id 变了，可其实是同一段 —— 不清掉的话，同一批内容会以
            #     新的 fact_id 再记一遍，支撑度虚高（这正是锚点不用 message_id
            #     想避免的事，只是当时没想到往左/往右补消息这条路）。
            # 顶掉旧记录、写新事实、记"这段分析过了"必须在同一个事务里。
            # 三个独立提交时，中间失败/并发会留下半截状态：片段没标记 →
            # 下轮重抽 → 措辞一变 fact_id 就不同 → 重复事实永久留下。
            # `response` 一起写进去：它就是"这段对话抽出来的是什么"，紧跟着的
            # 下一段要拿它当上下文（见 `ExtractResponse`）。
            write = self._profiles.save_episode_analysis(
                episode,
                draft.facts,
                stale_episode_ids=_stale_records(episode, analyzed, force=force),
                model=self._analyst.model,
                response=draft.response,
            )
            facts_saved += write.facts_saved
            facts_forgotten += write.facts_forgotten
            analyzed_count += 1
            messages_analyzed += len(episode.messages)

        # 这一轮抽完了：把攒的那份记忆清掉（**你的要求**）。它只服务"接着上一段读"
        # 这一件事 —— 事实本身已经在 `profile_fact` 里了，留着只是白占地方、
        # 还会让下一轮把旧段当上下文。清的是那一列，"这段分析过了"的记录照旧留着。
        self._profiles.clear_extract_responses(session_id)

        # ---- 渲染画像 ----
        facts = list(self._profiles.list_facts(session_id))
        if not facts:
            warnings.append(
                "还没有任何事实（片段可能都还没分析）—— 这一轮不写新卡"
                "（上一版若有文字就原样留着）"
            )

        weights = compute_scene_weights(closed, facts, now=now)
        groups = group_facts(facts)
        episode_count = self._profiles.count_episodes(session_id)
        # 证据是**已分析片段**的账，不是这个聊天的账：事实只从分析过的片段里来。
        # 拿 len(messages) 当证据，会让"只读了 46 条"的卡看起来读过一万条 ——
        # 连可信度判定都会跟着虚高（实测踩过）。渲染卡的 prompt 用的也是这个数。
        evidence = self._profiles.analyzed_evidence(session_id)
        # 上一版卡拿去当底稿：事实是一点点攒的，卡也该一点点长。让模型在旧卡上
        # 改（该删的删、该留的留），而不是每轮从零重新猜一遍 —— 否则同一批事实
        # 每轮会写出不一样的卡，版本号涨了却看不出"哪里变了"。首次没有旧卡，跳过。
        previous = self._profiles.get_contact_profile(session_id)
        # **事实没变就不重渲；事实变了也按间隔攒着渲。** 卡上模型写的那些字
        # （基本事实、场景描述、态度）只从事实来 —— 一条事实都没变，再渲一次
        # 只能得到一张意思相同、措辞不同的卡。2026-10-19 那轮给 7 个人全重渲了
        # 一遍，8 次调用花掉 25040 输入 token，其中两张卡的 payload 与上一版逐字节相同。
        #
        # 事实是**每天**抽的（daily 传 render_interval_days=7），卡是**攒一周**
        # 再重渲一次：新事实先落库，下一张卡一起吸收。第一次建卡（没有上一版）
        # 和 `--force` 不受间隔限制 —— 没有旧文字可沿用，或者调用方明确要重抽。
        facts_written = facts_saved > 0 or facts_forgotten > 0
        # **攒着没渲的事实也要算"变了"**。只看本轮有没有新事实的话：
        # 第 1 天来事实（卡没到期，先攒着），到第 7 天恰好没有新事实 →
        # 判定"没变"→ 不渲染；那批事实可能从此永远进不了卡。
        pending_since = self._profiles.render_pending_since(session_id)
        facts_changed = facts_written or pending_since is not None
        # 间隔 **只按定时任务算**：手动 `profile_cli refresh` 渲的卡不推进锚点，
        # 否则围着一个人手动刷两次，这一周的节奏就被推到下周（2026-10-26 的问题）。
        anchor = self._profiles.auto_render_anchor(session_id)
        if anchor is None and previous is not None:
            # 老库还没有锚点、或者这个人只被手动渲过：退回"上一版的时间"当锚点。
            # **不能当成"从没渲过"** —— 那会让刚手动渲完的卡第二天又渲一次。
            anchor = previous.updated_at
        if not compose:
            # daily：**只抽事实，不写卡**。攒下的由 weekly 一次性渲进去
            # （`profile_render_pending` 就是"还欠一张卡"的名单）。
            should_render = False
        elif not extract:
            # weekly：人已经由调用方挑好（这周更新过事实的），不按间隔卡
            should_render = True
        elif force or previous is None:
            should_render = True
        elif not facts_changed:
            should_render = False
        elif render_interval_days > 0 and anchor is not None:
            # **按日历日比**，不拿"整 7×24 小时"量：daily 每天 05:00 跑，而上一轮
            # 要是 07:52 开的头，7 天后 05:00 还差 2 小时 50 分 —— 于是永远晚一天
            # 才到期（真跑里 10-19 那批卡就这么被错过了一轮）。
            should_render = (now.date() - anchor.date()).days >= render_interval_days
        else:
            should_render = True
        if not should_render and facts_written and pending_since is None:
            # 记进库，别只活在这一次调用的内存里。已经有标记就不覆盖：
            # 记的是"最早那批事实从什么时候开始等"，不是最后一次抽事实的时间。
            self._profiles.mark_render_pending(session_id, at=now)

        draft = None
        if should_render:
            try:
                draft = self._analyst.compose_contact(
                    display_name=session.display_name,
                    is_group=session.is_group,
                    weights=weights,
                    groups=groups,
                    messages=messages,
                    episode_count=episode_count,
                    evidence_messages=evidence.messages,
                    previous=previous,
                    unknown_scenes=unknown_scenes,
                )
            except LlmError as e:
                # **不写空卡**。渲染失败只说明这轮没写出新文字，不说明这个人没有画像：
                # 拿 draft=None 一路存下去，会把上一版的结论和态度整段抹成空，
                # 还郑重其事地记成一个新版本（回复链的依据当场从"有画像"掉到"没画像"）。
                # 事实和统计该更新的照常更新，模型写的那部分**留着上一版**。
                warnings.append(f"渲染关系卡失败，这轮保留上一版的文字：{e}")
                draft = None

        scene_texts = {
            text.scene: text
            for text in (draft.scene_texts if draft else _previous_scene_texts(previous))
        }
        if unknown_scenes:
            # 去重保序：同一句"认不出来"每段对话都会再报一次，攒一起看才有用
            kinds = list(dict.fromkeys(unknown_scenes))
            shown = "、".join(f"「{value}」" for value in kinds[:5])
            rest = f" 等 {len(kinds)} 种" if len(kinds) > 5 else ""
            warnings.append(
                f"模型写了一级场景 {len(unknown_scenes)} 处我们没认出来：{shown}{rest}"
                f"（都按「其他」算了 —— 老出现就往 scenes.py 的词表里加）"
            )
        my_avg, their_avg = summarize_lengths(messages)
        style = analyze_style(messages)
        theirs = [m for m in messages if m.sender_role is not SenderRole.USER]
        their_opaque = opaque_ratio(theirs)
        # 条数和"在哪儿"是**同一次统计的两个面**：都从这一份消息列表来
        their_voice_msgs = untranscribed_voices(theirs)
        their_voice = len(their_voice_msgs)
        if their_opaque >= OPAQUE_WARN_RATIO:
            # 语音转写要点开聊天才有，所以这句提醒要能指导用户动手
            hint = (
                f"（其中 {their_voice} 条语音还没转写：在微信里点开这个聊天，"
                f"微信转完下次同步就能补上）" if their_voice else ""
            )
            warnings.append(
                f"对方 {their_opaque:.0%} 的消息是语音/图片/文件（看不到内容），"
                f"画像对 TA 的覆盖不完整，别把「话少」当成结论{hint}"
            )
        # 证据是**已分析片段**的账（上面算过了）。这里只把它和统计一起写进卡。
        profile = ContactProfile(
            session_id=session_id,
            display_name=session.display_name,
            is_group=session.is_group,
            updated_at=now,
            evidence_messages=evidence.messages,
            evidence_episodes=episode_count,
            evidence_facts=len(facts),
            evidence_from=evidence.first_at,
            evidence_to=evidence.last_at,
            first_message_at=messages[0].timestamp if messages else None,
            last_message_at=messages[-1].timestamp if messages else None,
            basic_facts=draft.basic_facts if draft else (previous.basic_facts if previous else ()),
            scenes=_facets_from_weights(weights, scene_texts),
            attitude=draft.attitude if draft else (previous.attitude if previous else None),
            stats=ProfileStats(
                messages=len(messages),
                my_messages=sum(1 for m in messages if m.sender_role is SenderRole.USER),
                their_messages=sum(1 for m in messages if m.sender_role is not SenderRole.USER),
                my_avg_length=my_avg,
                their_avg_length=their_avg,
                my_emoji_rate=style.emoji_rate,
                my_short_reply_ratio=style.short_reply_ratio,
                their_opaque_ratio=their_opaque,
                their_untranscribed_voice=their_voice,
                their_untranscribed_voice_at=tuple(
                    m.timestamp for m in their_voice_msgs[:VOICE_POSITION_LIMIT]
                ),
            ),
        )
        if not should_render:
            # 这一轮只抽事实，卡不动：版本号、时间戳、文字都保持上一版。
            # **连库都不写** —— 每天写一版一模一样的卡，版本历史就成噪音了。
            version = previous.version if previous is not None else 0
            stored = previous
        elif should_render and draft is None:
            # 模型这轮没写出新文字（超时/限流）。**不落新版本、不推进 updated_at**：
            # 一推进就等于把 7 天的闸门重新计时，这批事实要再等一周才重试。
            # 上一版原样沿用；没有上一版就保持"还没有卡"，下一轮再试。
            version = previous.version if previous is not None else 0
            stored = previous
        # 事实没变、代码算出来的统计/权重也没变 → 连新版本都不落。
        # 版本号是给人看"这张卡什么时候**真的**变过"的；每天空涨一版，翻版本
        # 历史时满眼都是一模一样的卡，真正那次变化反而找不出来。
        elif (
            previous is not None
            and not facts_changed
            # version / updated_at 是落库时才定的两个数，比较内容时要先抹平
            and replace(
                profile, updated_at=previous.updated_at, version=previous.version
            ) == previous
        ):
            version = previous.version
            stored = previous
        else:
            # `auto=`：这次渲的算不算"定时任务那一版"（推进周节奏的锚点）。
            # 默认跟"传了间隔"一致；weekly 只渲不抽，要显式传 True。
            version = self._profiles.save_contact_profile(
                profile,
                auto=(render_interval_days > 0) if advance_anchor is None else advance_anchor,
            )
            # 存完再读回来：版本号/时间戳以库里为准，别把渲染时的旧值给调用方
            stored = self._profiles.get_contact_profile(session_id) or profile

        # 只有**真的调通并写出了新卡**才算把欠账还清。渲染失败时标记留着，
        # 下一轮（到期后）继续试 —— 不然失败那批事实会被当成"已经进卡了"。
        rendered = should_render and draft is not None
        if rendered:
            self._profiles.clear_render_pending(session_id)
        elif should_render and facts_written:
            self._profiles.mark_render_pending(session_id, at=now)

        return ContactRefreshResult(
            session_id=session_id,
            display_name=session.display_name,
            is_group=session.is_group,
            episodes_total=len(closed),
            episodes_analyzed=analyzed_count,
            episodes_failed=failed,
            episodes_remaining=remaining,
            messages_total=len(messages),
            messages_analyzed=messages_analyzed,
            facts_saved=facts_saved,
            facts_forgotten=facts_forgotten,
            facts_total=len(facts),
            profile_rendered=rendered,
            profile_version=version,
            profile=stored,
            warnings=tuple(warnings),
        )

    def refresh_many(
        self,
        session_ids: Sequence[str],
        *,
        max_episodes: int = DEFAULT_MAX_EPISODES,
        force: bool = False,
        render_interval_days: int = 0,
        extract: bool = True,
        compose: bool = True,
        advance_anchor: bool | None = None,
        now: datetime | None = None,
    ) -> ProfileRefreshResult:
        """按顺序刷多个联系人（单个失败不影响后面的）。"""
        now = now or datetime.now()
        results: list[ContactRefreshResult] = []
        for session_id in session_ids:
            try:
                results.append(
                    self.refresh_contact(
                        session_id, max_episodes=max_episodes, force=force,
                        render_interval_days=render_interval_days,
                        extract=extract, compose=compose,
                        advance_anchor=advance_anchor, now=now,
                    )
                )
            except Exception as e:  # noqa: BLE001 —— 一个人出错不该带走整轮
                # 不接住的话，名单第 3 个人身上一个意外（坏数据、sqlite 锁）
                # 会让后面的人一个都不刷，而日志里只有一条 traceback。
                results.append(
                    ContactRefreshResult(
                        session_id=session_id,
                        display_name=session_id,
                        warnings=(f"刷新这个人时出错，跳过：{type(e).__name__}：{e}",),
                    )
                )
        return ProfileRefreshResult(results=tuple(results))

    # ------------------------------------------------------------ 用户画像

    def refresh_user(
        self,
        *,
        session_limit: int = 50,
        now: datetime | None = None,
        auto: bool = False,
    ) -> UserRefreshResult:
        """汇总所有联系人里"关于我"的事实，渲染全局用户画像。

        风格统计是**逐条消息数出来的**（比让模型总结准得多），模型只写
        traits / boundaries / 我在不同关系里的口径差异。

        `auto=True` 只给**定时任务**传：那一版才推进 30 天的锚点。手动
        `profile_cli refresh` 也会走到这里，传 False —— 手动刷几次就把 30 天
        推后几个月，那张卡会一直等不到重写。
        """
        now = now or datetime.now()
        warnings: list[str] = []

        sessions = self._messages.list_sessions(limit=session_limit)
        mine: list[ChatMessage] = []
        for session in sessions:
            mine.extend(
                m for m in read_all(self._messages, session.session_id)
                if m.sender_role is SenderRole.USER
            )

        facts = self._profiles.list_facts(subjects=[FactSubject.USER, FactSubject.RELATION])
        style = analyze_style(mine, contacts_covered=len(sessions))
        groups = group_facts(facts)

        previous = self._profiles.get_user_profile()
        draft = None
        if groups:
            try:
                draft = self._analyst.compose_user(
                    style=style, groups=groups,
                    # 几个联系人 —— 这里数得清（事实带着 session_id），
                    # 别让适配器拿"有几条不同的结论"去顶，那不是人数。
                    contacts=len({f.session_id for f in facts}),
                )
            except LlmError as e:
                warnings.append(f"渲染用户画像失败，这轮保留上一版，下轮重试：{e}")
        else:
            warnings.append("还没有关于我自己的事实，先刷新几个联系人再来")

        contacts = len({f.session_id for f in facts})
        profile = UserProfile(
            updated_at=now,
            contacts_analyzed=contacts,
            facts_used=len(facts),
            style=style,
            traits=draft.traits if draft else (),
            boundaries=draft.boundaries if draft else (),
            tones=_tones_with_numbers(
                draft.tones if draft else (), sessions, self._messages
            ),
        )

        if draft is None:
            # **不写空画像**。一次超时/限流不该把上一版的结论抹掉，更不该
            # 因此把 30 天的闸门重新计时。没有上一版时也不落一版空的 v1 ——
            # 等模型真写出东西再建。updated_at 不动，下一轮照样到期重试。
            return UserRefreshResult(
                contacts_analyzed=contacts,
                facts_used=len(facts),
                style_messages=style.messages,
                profile_version=previous.version if previous is not None else 0,
                profile=previous,
                rendered=False,
                warnings=tuple(warnings),
            )

        # 内容一样就不涨版本：30 天到期、但 USER/RELATION 事实没变时，
        # 重渲只会得到同一张卡 —— 版本历史不该多出一版没有新东西的记录。
        if previous is not None and replace(
            profile, updated_at=previous.updated_at, version=previous.version
        ) == previous:
            return UserRefreshResult(
                contacts_analyzed=contacts,
                facts_used=len(facts),
                style_messages=style.messages,
                profile_version=previous.version,
                profile=previous,
                rendered=False,
                warnings=tuple(warnings),
            )

        version = self._profiles.save_user_profile(profile, auto=auto)
        stored = self._profiles.get_user_profile() or profile
        return UserRefreshResult(
            contacts_analyzed=profile.contacts_analyzed,
            facts_used=profile.facts_used,
            style_messages=style.messages,
            profile_version=version,
            profile=stored,
            rendered=True,
            warnings=tuple(warnings),
        )

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _select_batch(
        closed: Sequence[ConversationEpisode],
        analyzed: Sequence[AnalyzedSpan],
        max_episodes: int,
        force: bool,
    ) -> tuple[list[ConversationEpisode], int]:
        """挑本轮要分析的片段：**从最旧到最新**，最多 max_episodes 个。

        正序不是随便定的：事实是一条条攒起来的，模型每轮看到的是"到目前为止的
        全部事实"。从头往后读，它才能看见这段关系**从最初到最近的变化**
        （一开始什么样、后来怎么变的），而不是一上来就抓住最近几句话下结论。
        代价是欠账要把早期那批分析完才轮到最近的 —— 攒够一轮就该追平。

        `force` 时不论新旧都重抽；否则"要分析"= 没分析过 **或** 分析过但这段对话
        后来变了（补进了消息、锚点跟着挪了位）。后者必须重来一遍，不然要么
        留着旧的当没看见新消息，要么和新结论一起把支撑度撑虚（见 `_stale_records`）。

        返回（本轮要分析的片段, 还欠多少个）。max_episodes<=0 表示不限；
        **欠账只数"一次都没分析过"的**：重抽是还旧账，不是还新账。
        """
        ordered = sorted(closed, key=lambda e: e.end)
        known = {span.episode_id for span in analyzed}
        owed = [e for e in ordered if e.episode_id not in known]
        if force:
            batch = ordered if max_episodes <= 0 else ordered[:max_episodes]
            # 重抽的这批就算分析过了 —— 欠账数的是"还剩多少个一次都没看过"。
            # 这里曾经直接写 0，于是 --force 只重抽 1 个片段却报"一个都不欠"。
            done = {e.episode_id for e in batch}
            return batch, len([e for e in owed if e.episode_id not in done])
        pending = [
            e for e in ordered
            if e.episode_id not in known or _stale_records(e, analyzed, force=False)
        ]
        batch = pending if max_episodes <= 0 else pending[:max_episodes]
        return batch, len(pending) - len(batch)


def _stale_records(
    episode: ConversationEpisode,
    analyzed: Sequence[AnalyzedSpan],
    *,
    force: bool,
) -> list[str]:
    """这个片段要**顶掉**哪几条已分析记录。

    force 时是"它自己"（同锚点，或同一段对话的旧记录 —— 补进消息后锚点会挪位）；
    平时是"同一段对话的旧记录"：锚点或正文变了都算，见 `AnalyzedSpan.covers_same_talk`。
    清理和重跑总是成对出现：只重跑不清理 = 同一批内容记两遍，只清理不重跑 = 白丢。
    """
    if force:
        # 「它自己」不能只认同一个 episode_id：补进更早的消息后锚点会挪位、
        # episode_id 跟着变，但其实是同一段对话。只按 id 找的话，`--force`
        # 重抽完会把旧的另一份留着 —— 同一批内容记两遍，支撑度虚高。
        return [
            span.episode_id
            for span in analyzed
            if span.episode_id == episode.episode_id or span.covers_same_talk(episode)
        ]
    return [span.episode_id for span in analyzed if span.covers_same_talk(episode)]


def _previous_scene_texts(previous: ContactProfile | None) -> tuple[SceneText, ...]:
    """上一版卡里**模型写过的**场景文字，拿来顶替这轮没渲染出来的那份。

    只搬文字，不搬数字（权重是代码算的，由 `_facets_from_weights` 现算）——
    跟上一版卡回放给模型看时只回放文字是同一个道理。
    """
    if previous is None:
        return ()
    return tuple(
        SceneText(scene=facet.scene, description=facet.description,
                  my_response=facet.my_response, notes=facet.notes)
        for facet in previous.scenes
        if facet.description or facet.my_response or facet.notes
    )


def _facets_from_weights(
    weights: Sequence[SceneWeight], texts: dict[Scene, SceneText]
) -> tuple[SceneFacet, ...]:
    """场景片段以**代码算出的权重表**为准：模型没描述的留着（只是没文字），
    模型凭空多写的场景进不来（没有证据的场景不该出现在关系卡里）。"""
    facets: list[SceneFacet] = []
    for weight in weights:
        text = texts.get(weight.scene)
        facets.append(
            SceneFacet(
                scene=weight.scene,
                description=text.description if text else "",
                my_response=text.my_response if text else "",
                notes=text.notes if text else (),
                weight=round(weight.weight, 3),
                trend=weight.trend,
                message_count=weight.message_count,
                recent_count=weight.recent_count,
                fact_count=weight.fact_count,
                confidence=weight.confidence,
            )
        )
    return tuple(facets)


def _tones_with_numbers(
    tones: Sequence[ToneDraft],
    sessions: Sequence[ChatSession],
    repo: MessageRepository,
) -> tuple[RelationTone, ...]:
    """模型只报"这类关系里有谁"，平均句长由代码从这些会话里数出来。"""
    session_ids = {s.display_name: s.session_id for s in sessions}
    cached: dict[str, list[int]] = {}

    def lengths_of(session_id: str) -> list[int]:
        if session_id not in cached:
            cached[session_id] = [
                len(m.content)
                for m in read_all(repo, session_id)
                if m.sender_role is SenderRole.USER
            ]
        return cached[session_id]

    results: list[RelationTone] = []
    for tone in tones:
        lengths: list[int] = []
        names: list[str] = []
        for name in tone.contacts:
            session_id = session_ids.get(name)
            if not session_id:
                continue          # 模型提了个不存在的名字，直接不要
            names.append(name)
            lengths.extend(lengths_of(session_id))
        results.append(
            RelationTone(
                relation_type=tone.relation_type,
                description=tone.description,
                avg_length=round(sum(lengths) / len(lengths), 1) if lengths else None,
                sample_contacts=tuple(names),
            )
        )
    return tuple(results)
