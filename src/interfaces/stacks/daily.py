# src/interfaces/stacks/daily.py
"""每天跑一轮的任务 —— **跑完就退出**，不自己守夜。

定时交给系统（launchd / crontab），Python 只负责"跑一次、把话说清楚、返回退出码"。
自己守夜要处理的东西（进程会不会挂、重启后状态对不对、睡眠/唤醒怎么办）全都
不该由这个项目重新发明一遍。

一轮的顺序，每一步都只干一件事：

    1. contacts        一次调用            → 底册：有哪些人、谁是**新加的**
    2. 探测            逐个 history --limit 1 → 每个人最后一条消息是几点的
                                              首次要连查两千多个人，探一个存一个
    3. 定名单          「最近有联系」的人
    4. 拉消息          增量 + 按时间重拉最近几天（捞后到的语音转写）
    5. 刷事实          逐个联系人，从最旧的片段往最新抽事实（**每天都做**）
       渲关系卡        **daily 不写卡**（2026-11-02 起重构）：事实攒着，
                      周一 04:00 的 weekly 把"这周更新过事实的人"一起渲
       渲我的画像      **也不在 daily**：同样是 weekly 那一步（满 30 天才重渲）
    6. 灌索引          有事实 **且热度达标**的人 → 嵌进记忆向量库（回复链检索用的那一份）

**每天花钱的只有抽事实和嵌入**：卡和"我的画像"都在 weekly 渲 —— 卡上的字只从
事实来，事实没变重渲一遍只会换一套措辞；事实变了也攒着，由 weekly 一周渲一次。

第 1、2 步分开是有意的：第 1 步天天做（免费），第 2 步只在没探过的人身上做。

**第 6 步是这条链的最后一环**：事实抽完不进向量库，回复链检索到的就还是上周那一份
（它查的是向量库，不是事实表）—— 于是答的仍是上周的事，而且**不报错**。这就是
"索引里 500 条 / 事实 2320 条"那回事：手动 `rag_cli ingest` 才灌，没人每天叫它，
越跑越对不齐。名单跟那条命令**同一份起点**（`sessions_with_facts`），但 daily 要
再过一道**热度**（`sessions_in_rag`）：只有连热四周、已经进了 RAG 的人（以及缩过 /
永久保留的）才继续维护索引；冷的人不花这笔嵌入钱，他的旧分区也顺手清掉。
灌法不同：每天只嵌**索引里还没有的**（`incremental=True`，按 fact_id 认人，顺手清掉
已忘掉的事实和不再挑中的分区），`rag_cli ingest` 仍是整份重灌（人工修索引时用，
**不按热度挑** —— 那是"我想灌谁就灌谁"的手动口子）。

跑完顺手记一行流水（`job_run`）：谁被挡掉了、探了多少人、欠多少片段、花了多少。
同样的东西命令行也打了一份，但那份在定时器那边、没人翻 —— 而"今晚为什么没刷
妈妈"的答案，多半就在**不调模型的**那几步里。见 `application/ports/job_run_log.py`。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from src.application.dtos.profile_result import ProfileRefreshResult
from src.application.dtos.serialization import dump_time
from src.application.ports.wechat_gateway import WeChatGatewayError
from src.application.use_cases.contact_book import ContactBookUseCase
from src.application.use_cases.profile_refresh import (
    DEFAULT_MAX_EPISODES,
    DEFAULT_RESYNC_DAYS,
)
from src.application.use_cases.run_record import DAILY_RUN_KIND, finish_run, start_run
from src.domain.entities.known_contact import KnownContact
from src.domain.services.contact_roster import DEFAULT_RECENT_DAYS
from src.infrastructure.config import (
    DEFAULT_DB_PATH,
    DEFAULT_REGISTRY_PATH,
    missing_key_hint,
)
from src.interfaces.stacks.memory_index import (
    MemoryNotConfigured,
    RagRegistryUnavailable,
    build_index_stack,
    sessions_in_rag,
)
from src.interfaces.stacks.profile import (
    build_profile_stack,
    refresh_contact_set,
)
from src.interfaces.views.usage import render_usage

DEFAULT_PROBE_LIMIT = 0        # 0 = 这一轮把没探过的都探完
PROBE_LOG_EVERY = 200          # 每探这么多个人打一行，让人看得见在动

# 不进 daily 名单的会话 —— **一眼能核对的名单**，不推规则。
# 快睡别熬了是我的小号：本地记录照样留着，但每天那一轮不再拉它、不抽事实、
# 不建画像。手动 refresh 和「该怎么回」仍然能用（这是 2026-10-18 定的范围）。
DAILY_EXCLUDED: dict[str, str] = {
    "wxid_czixiu8wukok22": "我的小号（快睡别熬了）",
}


@dataclass
class DailyReport:
    """一轮跑完交出去的东西 —— 每一步的数字都要能对上人。"""

    ran_at: datetime
    recent_days: int
    book_total: int = 0
    newcomers: tuple[KnownContact, ...] = ()
    skipped_contacts: tuple[tuple[str, str], ...] = ()
    probed: int = 0
    probe_found: int = 0
    probe_empty: int = 0
    probe_failed: tuple[tuple[str, str], ...] = ()
    probed_remaining: int = 0
    recent: tuple[KnownContact, ...] = ()
    refresh: ProfileRefreshResult | None = None
    # daily **不再渲我的画像**（2026-11-02 挪到 weekly，见 `compose_user_profile`）。
    # 字段留着是因为：历史行里有它，后台页面按这个名字读；新行就是 0。
    user_profile_version: int = 0
    # 灌索引（细节记忆）那一步。没灌的话 `memory_skipped` 说清为什么 ——
    # "没配嵌入 key"和"还没人有事实"不是一回事，混成一句就查不出来了。
    memory_indexed: int = 0        # 灌了几个人的索引
    memory_facts: int = 0          # 嵌了几条事实
    memory_calls: int = 0          # 几次嵌入调用
    memory_skipped: str = ""
    llm_missing: bool = False
    warnings: tuple[str, ...] = field(default=())

    @property
    def episodes_failed(self) -> int:
        return self.refresh.episodes_failed if self.refresh is not None else 0

    @property
    def model_broken(self) -> bool:
        """**碰了片段、却一个都没跑成** —— key 失效、配额用尽、模型名写错。

        这是最危险的一种状态：报告里写着"分析片段 0，还欠 393 个片段"，
        看着像"欠账多、慢慢追"，其实是**一条事实都攒不出来**。

        判成"全灭"而不是"有失败就报"，是因为两者的性质不同：偶发一次失败
        下轮重试就够了（片段本来就是攒着慢慢分析的），天天为它报一次警纯属噪音；
        而全灭是**每轮重复发生且自己好不了**的，必须让定时器的日志里有非零退出码。
        """
        result = self.refresh
        if result is None:
            return False
        return result.episodes_analyzed == 0 and result.episodes_failed > 0


@dataclass
class MemoryIndexStep:
    """第 6 步（灌索引）的结果 —— 四个数进流水，没灌就说清为什么。"""

    indexed: int = 0        # 灌了几个人
    facts: int = 0          # 嵌了几条事实
    calls: int = 0          # 几次嵌入调用
    skipped: str = ""       # 没灌的原因（空 = 灌了）
    failed: bool = False    # 是"出错了"还是"本来就不该灌"


def _index_memory(
    db_path: str | Path | None,
    config_path: str | Path | None,
    *,
    enabled: bool,
    registry_path: str | Path | None = None,
    log=print,
) -> MemoryIndexStep:
    """把**热度达标**、且有事实的人的细节记忆灌进向量库。

    跟 `rag_cli ingest`（不带人名）同一套起点，但多一道热度：灌索引是派生数据，
    冷的人每天为它付嵌入钱不值当，他的记忆也不该被回复链检索到。谁算"热"由
    `rag_registry` 说了算（`rag_lifecycle`：连热四周才进；缩过 / 永久保留的照样维护）。

    这一格**没有"退化成全塞"的说法**（`build_index_stack` 没配嵌入就直接抛）——
    但这条链上有：回复那边缺了嵌入照样出候选，只是退回按时间全塞。所以这里
    "没配 key"不是错，记一句就往下走。
    """
    if not enabled:
        log("[记忆] 命令行说了 --no-index，这一轮不灌索引")
        return MemoryIndexStep(skipped="命令行指定不灌（--no-index）")
    try:
        with build_index_stack(db_path, config_path=config_path) as memory:
            # 屏蔽名单在这里也要生效：手动 refresh 过的小号可能已经攒了事实，
            # 不挡的话每天照样花嵌入钱，它的记忆也照样能被检索到。
            picked, held = sessions_in_rag(
                memory.profiles, memory.messages,
                registry_path=registry_path,
                exclude=tuple(DAILY_EXCLUDED),
            )
            if held:
                # 说清楚"不是没人有事实，是热度没到" —— 不然看着像索引漏了。
                log(
                    f"[记忆] 这 {len(held)} 个人有事实但没达到热度（连热四周），"
                    f"不灌索引，旧分区也清掉："
                    + "、".join(display_name for _, display_name in held)
                )
            # 增量：只嵌索引里还没有的，不再每天把几千条事实重嵌一遍。
            stats = memory.index.index_many(picked, incremental=True)
            # 事实已经没了、或者被屏蔽 / 不够热的人，旧向量整片清掉 —— 索引是派生数据。
            pruned = memory.index.prune_except({sid for sid, _ in picked})
            if not picked and not held and not pruned:
                log("[记忆] 还没有人有事实 —— 等画像攒出事实再来")
                return MemoryIndexStep(skipped="还没有人有事实")
    except MemoryNotConfigured:
        log("[记忆] 没配嵌入 key，这一轮没灌索引（回复链会退回按时间全塞）")
        return MemoryIndexStep(skipped="没配嵌入 key")
    except RagRegistryUnavailable as error:
        # **不灌也不清**：拿"谁都没达标"去 prune，一次坏文件就能把整个记忆索引删光。
        log(f"[记忆] {error}（等下一次每周判定把状态写回来，再灌）")
        return MemoryIndexStep(skipped=str(error))
    except Exception as error:  # noqa: BLE001 —— 见下面：派生数据，不该拖垮这一轮
        # 索引是**派生**的：事实和画像这时候已经落库了，灌不进去不影响它们，
        # `rag_cli ingest` 随时能补。所以记一句就往下走 —— 但**必须说出来**，
        # 不然又变成"索引悄悄落后、页面看着一切正常"那种查不出来的毛病。
        note = f"{type(error).__name__}：{error}"
        log(f"[!] 灌索引失败（事实和画像不受影响，回头 rag_cli ingest 补）：{note}")
        return MemoryIndexStep(skipped=f"灌索引失败：{note}", failed=True)

    if picked:
        skipped = ""
    elif held:
        skipped = f"有事实的 {len(held)} 个人都没达到热度（连热四周）"
    else:
        skipped = "没有要灌的人"
    step = MemoryIndexStep(
        indexed=len(stats),
        facts=sum(item.embedded for item in stats),
        calls=sum(item.batches for item in stats),
        skipped=skipped,
    )
    if stats:
        log(f"[记忆] 灌了 {step.indexed} 个人的索引：嵌 {step.facts} 条 / {step.calls} 次调用")
    for item in stats:
        if item.dropped:
            log(f"        [{item.display_name}] 清掉 {item.dropped} 条已不在事实表里的旧索引")
    for session_id, dropped in pruned:
        log(f"        [{session_id}] 不够热 / 事实已不在 / 被屏蔽，删掉 {dropped} 条旧索引")
    return step


def run_daily_job(
    *,
    db_path: str | Path | None = None,
    account: str | None = None,
    executable: str = "wechat-cli",
    config_path: str | Path | None = None,
    registry_path: str | Path | None = None,
    recent_days: int = DEFAULT_RECENT_DAYS,
    probe_limit: int = DEFAULT_PROBE_LIMIT,
    max_episodes: int = DEFAULT_MAX_EPISODES,
    contacts_per_run: int = 0,
    resync_days: int = DEFAULT_RESYNC_DAYS,
    sync_first: bool = True,
    index_memory: bool = True,
    now: datetime | None = None,
    log=print,
    progress=print,
) -> DailyReport:
    """跑一轮，记下这一轮，返回报告。**异常不吞** —— 由调用方（系统定时器）看退出码。

    这一轮干了什么落在 `job_run` 里（后台管理看的就是它）。同样的东西命令行日志里
    也打了一份，但那份日志在定时器那边、没人翻；记在库里，"今晚为什么没刷妈妈"
    才答得上来 —— 答不了的多半是**不调模型**的那几步（没进名单、被当成公众号
    挡掉了、探测失败）。
    """
    now = now or datetime.now()
    t0 = datetime.now()          # 真实钟，只用来量这一轮跑了多久
    warnings: list[str] = []

    with build_profile_stack(
        db_path,
        account=account,
        executable=executable,
        config_path=config_path,
        recent_days=recent_days,
    ) as stack:
        # 先落一行"开始了"，跑完再补结尾 —— 中途被 kill 也留得下一行"没跑完"，
        # 那比什么都不留强（什么都不留，它跟"这一轮压根没跑"看着一模一样）。
        run_id = start_run(stack.run_log, DAILY_RUN_KIND, at=now)
        try:
            book = stack.contacts
            # 没配 key 也照样照快照、照样探测 —— 这两步不花钱、不调模型，先把"我认识谁"
            # 这件不依赖模型的事做完。只是画像那两步得跳过，并明确说出来。
            llm_ready = stack.config.llm_ready
            if not llm_ready:
                warnings.append("没有配置模型 key，这轮只更新底册，不建画像")
                log("[!] " + missing_key_hint())

            # ---- 1. 通讯录快照：谁是新的 ----
            # 这一步挂了不该把整轮带走：底册在本地库里，照样能按已有记录探、拉、
            # 刷画像。真正致命的（一个都拉不到消息）由第 4 步的 sync_all_failed
            # 报到退出码 3，不能在这一步就 traceback 掉。
            roster = None
            try:
                roster = book.refresh(now=now)
            except WeChatGatewayError as error:
                note = f"通讯录没拉成（改用本地底册继续）：{error}"
                warnings.append(note)
                log(f"[!] {note}")
            if roster is not None:
                log(
                    f"[底册] 共 {roster.update.total} 人"
                    f"（这次新加 {len(roster.newcomers)} 人，见过 {roster.update.refreshed} 人，"
                    f"挡掉 {len(roster.skipped)} 个公众号/系统会话/群）"
                )
                for name, reason in roster.skipped[:5]:
                    log(f"        挡掉 {name}：{reason}")
                if len(roster.skipped) > 5:
                    log(f"        …… 还有 {len(roster.skipped) - 5} 个")
                for contact in roster.newcomers:
                    log(f"        ★ 新联系人：{contact.display_name}（{contact.username}）")
            else:
                log(f"[底册] 沿用本地已有的 {book.total()} 人")

            # ---- 2. 探"最后一条消息是几点的" ----
            pending = book.pending_count()
            if pending:
                log(f"[探测] 还有 {pending} 个人没探过，开始逐个查最后一条消息的时间……")
            summary = _probe(book, limit=probe_limit, now=now, log=log, progress=progress)
            if summary.attempted:
                log(
                    f"[探测] 查了 {summary.attempted} 个人："
                    f"有记录 {len(summary.found)}，从没聊过 {len(summary.empty)}，"
                    f"失败 {len(summary.failed)}"
                )
            if summary.failed:
                warnings.append(summary.remaining_hint)
                log(f"[探测] {summary.remaining_hint}")

            # ---- 3. 定名单：最近有联系的人（先剔掉明确屏蔽的）----
            raw_recent = book.recent(now=now)
            excluded = tuple(
                (c.display_name, DAILY_EXCLUDED[c.username])
                for c in raw_recent if c.username in DAILY_EXCLUDED
            )
            recent = [c for c in raw_recent if c.username not in DAILY_EXCLUDED]
            if contacts_per_run > 0:
                recent = recent[:contacts_per_run]
            log(
                f"[名单] 最近 {recent_days} 天有联系的 {len(raw_recent)} 人"
                f"（底册 {book.total()} 人）→ 建卡 {len(recent)} 人"
            )
            for name, reason in excluded:
                log(f"[屏蔽] {name}：{reason}（不进 daily 名单）")
            if not recent:
                warnings.append("名单是空的 —— 底册还没探完，或者确实没人聊过天")

            # ---- 4+5. 拉消息、抽事实 ----
            # **两张卡都不在这里渲**（关系卡 / 我的画像）：一周一次，见
            # `profile.compose_recent` 和 `compose_user_profile`。
            result = None
            if llm_ready:
                result = refresh_contact_set(
                    stack,
                    [c.username for c in recent],
                    sync_first=sync_first,
                    resync_days=resync_days,
                    max_episodes=max_episodes,
                    # **daily 不写卡**（2026-11-02 起重构）：只抽事实，攒着；
                    # 卡由周一 04:00 的 weekly 一次性渲（见 `compose_recent`）。
                    compose=False,
                    now=now,
                )
                for item in result.results:
                    for warning in item.warnings:
                        log(f"        [{item.display_name}] {warning}")
                # **每天真正该干的就是这一格**：事实抽了没有、攒了多少。
                log(
                    f"[事实] 新增 {result.facts_saved} 条，重抽顶掉 {result.facts_forgotten} 条"
                    f"；关系卡这轮不渲（等周一 weekly 一起写）"
                )
                if result.sync_all_failed:
                    # 每个联系人的 warnings 里已经有各自的原因；这里再总结一句，
                    # 让退出码和 job_run 的 warning 一眼看得出"画像是在旧记录上刷的"。
                    warnings.append(
                        f"这一轮 {result.sync_failed} 个人的消息一条都没拉到 —— "
                        f"画像是在本地旧记录上刷的"
                    )
                # 记账。这轮花在哪、命中多少，没人盯着也得留在日志里 —— 攒几轮才看得出
                # 钱是被哪一类调用吃掉的（定时任务里没有别的地方会报这个）。
                usage = render_usage(stack.clients)
                if usage:
                    log(usage)

            # ---- 6. 灌索引：有事实的人，进记忆向量库 ----
            #
            # **这一步不在 `if llm_ready` 里面**：事实是上一轮攒的，这一轮没 key
            # 也照样该把索引对齐。也不跟着渲卡走 —— 那是两件事（卡是给人看的，
            # 索引是回复链检索用的）。
            memory = _index_memory(
                db_path, config_path,
                enabled=index_memory, registry_path=registry_path, log=log,
            )
            if memory.failed:
                warnings.append(f"灌索引没成：{memory.skipped}")

            failed_probe = tuple(
                (contact.display_name, error) for contact, error in summary.failed
            )
            report = DailyReport(
                ran_at=now,
                recent_days=recent_days,
                book_total=roster.update.total if roster is not None else book.total(),
                newcomers=roster.newcomers if roster is not None else (),
                skipped_contacts=(roster.skipped if roster is not None else ()) + excluded,
                probed=summary.attempted,
                probe_found=len(summary.found),
                probe_empty=len(summary.empty),
                probe_failed=failed_probe,
                probed_remaining=book.pending_count(),
                recent=tuple(recent),
                refresh=result,
                memory_indexed=memory.indexed,
                memory_facts=memory.facts,
                memory_calls=memory.calls,
                memory_skipped=memory.skipped,
                llm_missing=not llm_ready,
                warnings=tuple(warnings),
            )
        except BaseException as exc:
            # 炸在哪也要写进那一行：定时器的 stderr 只有一串 traceback、而且不一定
            # 有人翻；这行是写给"回头来问为什么"的人的。BaseException 是因为
            # Ctrl-C 也算"没跑完"。
            finish_run(stack.run_log, run_id, DAILY_RUN_KIND, at=_end_at(now, t0),
                       error=f"{type(exc).__name__}：{exc}")
            raise
        finish_run(stack.run_log, run_id, DAILY_RUN_KIND, at=_end_at(now, t0),
                   detail=run_detail(report))
        return report


def _end_at(now: datetime, t0: datetime) -> datetime:
    """这一轮的终点：起点 + 真跑掉的时间。

    起点（`now`）可能是调用方指定的（测试里就是），所以不能直接 `datetime.now()` ——
    那样耗时就成了"从编的起点到现在"，一整轮变成几小时。
    """
    return now + (datetime.now() - t0)


def run_detail(report: DailyReport) -> dict[str, object]:
    """这一轮的报告，原样存进 `job_run.detail_json`。

    **字段名就是 `DailyReport` 的字段名**，不另起一套：命令行打印的、库里存的、
    以后页面上看到的，得是同一个词 —— 三处各起一个名，就得靠人猜它们是一回事。

    例外只有下面这几处，每处都有理由：

    - 联系人：`display_name`（备注 → 昵称 → wxid）是**算出来的**（property），
      `asdict` 带不出来 —— 而命令行打印的正是它（`★ 新联系人：妈妈（wxid_…）`）。
      补上它是为了库里那行自己就够用：页面不必再把那条规则推一遍（推歪了没人知道），
      而已经写下的历史行补不回来，只能趁现在。
    - 刷新那一段：见 `_refresh_detail`。
    - `ran_at`：它是真钟，`json.dumps(default=str)` 会写成
      `2026-10-15 08:28:06.973818` —— 带一串小数。这是给人看的，走
      `payloads.dump_time` 那一份拼法（页面上的时间、接口发出去的也是它），
      只到秒就够了，页面上那串小数才不会冒出来。
    """
    detail = asdict(report)
    detail["ran_at"] = dump_time(report.ran_at)
    detail["newcomers"] = [_with_name(c) for c in report.newcomers]
    detail["recent"] = [_with_name(c) for c in report.recent]
    detail["refresh"] = _refresh_detail(report.refresh)
    return detail


def _with_name(contact: KnownContact) -> dict[str, object]:
    return {**asdict(contact), "display_name": contact.display_name}


def _refresh_detail(result: ProfileRefreshResult | None) -> dict[str, object] | None:
    """刷画像那一段。**两件事：把整张画像摘掉、把几个数补上。**

    摘掉 `ContactRefreshResult.profile` 是因为它是那个人的画像**整块快照**（一个人
    一两千字，一轮十几个人就是几十 KB），而它跟 `contact_profile_version` 里的
    是同一份东西 —— 重复存一遍的代价是这一行在 sqlite3 里糊得没法看，而"能拿这行
    跟命令行那张对"正是留下 detail 的理由。画像的版本号留着，要看内容去画像那条线看。

    补上的那几个（`episodes_analyzed` 这些）是 `ProfileRefreshResult` 上的
    property —— 它们才算得出"这一轮是不是**碰了片段却一个都没跑成**"（key 失效、
    配额用尽），页面不重算：重算就是第二套口径，而它俩迟早会分叉。
    """
    if result is None:
        return None
    return {
        **asdict(result),
        "results": [
            {k: v for k, v in asdict(item).items() if k != "profile"}
            for item in result.results
        ],
        "contacts_refreshed": result.contacts_refreshed,
        "episodes_analyzed": result.episodes_analyzed,
        "episodes_failed": result.episodes_failed,
        "facts_saved": result.facts_saved,
        "facts_forgotten": result.facts_forgotten,
        "facts_changed": result.facts_changed,
        "profiles_rendered": result.profiles_rendered,
        "backlog": result.backlog,
    }


def _probe(book: ContactBookUseCase, *, limit, now, log, progress):
    """探一遍没探过的人。每 PROBE_LOG_EVERY 个报一次进度 —— 首次要跑几分钟。"""
    def on_event(event) -> None:
        if event.index % PROBE_LOG_EVERY == 0:
            progress(f"[探测] {event.index}/{event.total} ……")

    return book.probe_pending(limit=limit, now=now, progress=on_event)


# ---------------------------------------------------------------- 命令行

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="跑一轮日常任务（拉消息 → 抽事实 → 灌记忆索引），"
                    "跑完即退出；卡和我的画像由 weekly 渲。定时交给 launchd / crontab，见 README。"
    )
    # **默认必须跟着 config.toml 走**（跟其它入口一个口径）：以前这里写死
    # `DEFAULT_DB_PATH`，于是 `--config` 和环境变量里的 `db_path` 全被忽略 ——
    # 定时器是无人值守的，换机器/改盘之后会安静地往另一个库写（不存在就新建一个空库）。
    parser.add_argument("--db", default=None,
                        help=f"本地 SQLite 路径（默认跟 config.toml 的 db_path，缺省 {DEFAULT_DB_PATH}）")
    parser.add_argument("--config", default=None, help="配置文件路径（默认项目根 config.toml）")
    parser.add_argument("--registry", default=None,
                        help=f"RAG 登记处路径（默认 {DEFAULT_REGISTRY_PATH}）；灌索引按这里的准入状态挑人")
    parser.add_argument("--account", default=None, help="wechat-cli 账号")
    parser.add_argument("--executable", default="wechat-cli", help="wechat-cli 可执行文件")
    parser.add_argument("--recent-days", type=int, default=DEFAULT_RECENT_DAYS,
                        help=f"多少天内聊过算「最近有联系」（默认 {DEFAULT_RECENT_DAYS}）")
    parser.add_argument("--probe-limit", type=int, default=DEFAULT_PROBE_LIMIT,
                        help="这一轮最多探几个人（默认 0 = 探完为止）")
    parser.add_argument("--contacts", type=int, default=0,
                        help="这一轮最多给几个人建卡（默认 0 = 不限）")
    parser.add_argument("--episodes", type=int, default=DEFAULT_MAX_EPISODES,
                        help=f"每个联系人本轮最多分析几个片段（默认 {DEFAULT_MAX_EPISODES}）")
    parser.add_argument("--resync-days", type=int, default=DEFAULT_RESYNC_DAYS,
                        help=f"重拉最近几天（捞后到的语音转写，默认 {DEFAULT_RESYNC_DAYS}，0 关闭）")
    parser.add_argument("--no-sync", action="store_true", help="不拉新消息，只用本地已有记录")
    parser.add_argument("--no-index", action="store_true",
                        help="不灌记忆索引（要嵌入 key、要花一点钱；不灌的话回复链检索到的还是上一份）")
    return parser


def exit_code(report: DailyReport) -> int:
    """跑完一轮交给系统定时器的退出码。**输出没人盯，退出码是唯一会被看见的信号。**

        0  该干的干了（或者压根没到要调模型那步）
        2  没有模型 key —— 底册更新了，但画像建不了
        3  有 key 却一个片段都没跑成 —— key 失效 / 配额用尽 / 模型名写错；
           或者去拉消息的人**一个都没拉成**（wechat-cli 没登录 / 一直超时）

    2 和 3 分开是因为要动的地方不一样：2 是"去填 key"，3 是"去查 key、额度或网关"。
    """
    if report.llm_missing:
        return 2
    if report.model_broken:
        return 3
    if report.refresh is not None and report.refresh.sync_all_failed:
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_daily_job(
        db_path=args.db,
        account=args.account,
        executable=args.executable,
        config_path=args.config,
        registry_path=args.registry,
        recent_days=args.recent_days,
        probe_limit=args.probe_limit,
        max_episodes=args.episodes,
        contacts_per_run=args.contacts,
        resync_days=args.resync_days,
        sync_first=not args.no_sync,
        index_memory=not args.no_index,
    )

    print()
    print(f"[完成] {report.ran_at:%Y-%m-%d %H:%M}")
    for warning in report.warnings:
        print(f"[提醒] {warning}")
    result = report.refresh
    if result is not None:
        print(
            f"[画像] 刷了 {len(result.results)} 个联系人："
            f"分析片段 {sum(r.episodes_analyzed for r in result.results)}，"
            f"新增事实 {result.facts_saved}，"
            f"关系卡和我的画像留给 weekly，"
            f"还欠 {result.backlog} 个片段"
        )
        for item in result.results:
            if item.skipped_reason:
                print(f"        跳过 {item.display_name}：{item.skipped_reason}")
    if report.memory_skipped:
        print(f"[记忆] 这一轮没灌索引：{report.memory_skipped}")
    else:
        print(f"[记忆] 灌了 {report.memory_indexed} 个人的索引："
              f"嵌 {report.memory_facts} 条 / {report.memory_calls} 次调用")
    if report.probed_remaining:
        print(f"[下次] 还有 {report.probed_remaining} 个人没探过，下轮接着探")
    if report.refresh is not None and report.refresh.sync_all_failed:
        print(f"[同步] 这轮去拉了 {report.refresh.sync_failed} 个人，"
              "一条消息都没拉到 —— wechat-cli 没登录 / 超时，画像是在旧记录上刷的")
    if report.episodes_failed:
        print(f"[模型] 这轮有 {report.episodes_failed} 个片段调用失败（下轮重试）")
    if report.model_broken:
        print("[模型] 这轮一个片段都没跑成 —— key 失效 / 配额用尽 / 模型名写错，"
              "再跑也是这个结果，先修它")

    return exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
