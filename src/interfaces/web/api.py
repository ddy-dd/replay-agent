# src/interfaces/web/api.py
"""后台管理的 JSON 接口 —— 页面的数据来源，纯函数：不碰库、不排版。

页面原来是在这里服务端拼 HTML 的，现在改成本地前端应用（`web/`）：Python 只管
**取数**，排版和跳转全在那个 React 应用里。这么切的理由：

- 页面要能翻页、切版本、展开某一行的 prompt，而不整页刷新 —— 那是前端该干的事；
- 但"这个数是怎么算出来的"不能藏起来，所以这里**只做序列化**：字段名跟领域实体
  一一对应，前端拿到的就是 `evidence_facts` 这些原名，不是另起一套叫法。

两条口径跟着代码走、不跟着页面走：

- 时间统一发**本地时间字符串**（`2026-10-14 22:31:05`），前端只做切片显示。
  发 ISO 带时区的串会让 `new Date("2026-10-14 22:31:05")` 在不同浏览器上解析出
  不同结果 —— 一个自己看的页面，不该有这种不确定性。
- **数字发原始值**（token 数、条数），K/M 这种紧凑写法在前端做。库里是 12345，
  接口就发 12345。
"""

from __future__ import annotations

from datetime import datetime

from src.application.dtos.dashboard import ChainStep, ContactPage, LogPage, RunListPage, RunPage
from src.application.dtos.payloads import profile_payload, user_payload
from src.application.dtos.serialization import dump_time
from src.application.ports.job_run_log import JobRun
from src.application.ports.llm_call_log import CallRecord, CallStat
from src.domain.entities.contact_profile import ContactProfile
from src.domain.entities.fact import Fact
from src.domain.entities.scenes import scene_label
from src.domain.entities.user_profile import UserProfile
from src.domain.repositories.profile_repo import ProfileVersionRef
from src.domain.services.profile_diff import FieldDiff
from src.interfaces.views.layout import day

# 联系人页最多摆几个版本 pill（跟页面上的 40 对齐；版本攒多了不该把页面撑爆）
VERSION_PILLS = 40


def _iso(value: datetime | None) -> str:
    """给页面看的时间。**跟存进库的那一个写法是同一个函数**（`payloads.dump_time`）
    —— 本地时间、到秒、不带小数，这条口径只该有一个拼法。"""
    return dump_time(value) or ""


def _day(value: datetime | None) -> str:
    """只到天 —— 证据跨度、聊天跨度这种一眼看的范围，带上时分秒只是噪音。"""
    return day(value, blank="")


# ---------------------------------------------------------------- 流水账

def call_json(call: CallRecord) -> dict:
    return {
        "at": _iso(call.at),
        "purpose": call.purpose,
        "contact": call.contact,          # 空的 = 公共（见 CallRecord.contact）
        "model": call.model,
        "prompt_tokens": call.prompt_tokens,
        "completion_tokens": call.completion_tokens,
        "total_tokens": call.total_tokens,
        "cache_hit_tokens": call.cache_hit_tokens,
        # 真花的那部分，页面上跟总量并排显示（记账的意义就在这个数上）
        "cache_miss_tokens": call.cache_miss_tokens,
        "elapsed_ms": call.elapsed_ms,
        "ok": call.ok,
        "error": call.error,
        "prompt": call.prompt,
        "response": call.response,
    }


def stat_json(stat: CallStat) -> dict:
    return {
        "purpose": stat.purpose,
        "calls": stat.calls,
        "failed": stat.failed,
        "total_tokens": stat.total_tokens,
        "cache_hit_tokens": stat.cache_hit_tokens,
        "cache_miss_tokens": stat.cache_miss_tokens,
        "hit_rate": stat.hit_rate,
    }


def log_json(page: LogPage) -> dict:
    filters = page.filters
    return {
        "has_log": page.has_log,
        "filters": {
            "purpose": filters.purpose_prefix,
            "contact": filters.contact,
            "failed": filters.only_failed,
            "days": filters.days,
            "limit": filters.limit,
            "offset": filters.offset,
            "filtered": filters.filtered,
            "describe": filters.describe(),
        },
        "rows": [call_json(row) for row in page.rows],
        "stats": [stat_json(stat) for stat in page.stats],
        "days": [
            {"day": day, "calls": calls, "tokens": tokens}
            for day, calls, tokens in page.days
        ],
        "purposes": list(page.purposes),
        "total": page.total,
        "overall_total": page.overall_total,
        # 这几个是"页头那几个 pill / 翻页按钮"要的，直接由 DTO 的属性算好发出去：
        # 前端再算一遍就是两套口径，迟早对不上。
        "tokens": page.tokens,
        "failed": page.failed,
        "has_more": page.has_more,
        "has_previous": page.has_previous,
        "page_label": page.page_label,
        "next_offset": filters.offset + len(page.rows),
    }


# ---------------------------------------------------------------- 一轮任务

def run_json(run: JobRun) -> dict:
    return {
        "id": run.id,
        "kind": run.kind,
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        # 没跑到结尾就是 null（不是 0）—— "不知道跑了多久"和"一瞬间跑完"是两回事
        "elapsed_ms": run.elapsed_ms,
        # 「跑完了」和「跑成了」分开给：没配 key 退 2 也是跑完了（见 JobRun.ok）
        "finished": run.finished,
        "ok": run.ok,
        "error": run.error,
        # 这一轮自己那份报告，原样给出去。**这里不认识它的形状，也不该认识** ——
        # 换个入口就是换一份（daily 存的是 DailyReport 的字段名），接口一行不用改。
        "detail": dict(run.detail),
    }


def runs_json(page: RunListPage) -> dict:
    return {
        "has_runs": page.has_runs,
        "rows": [run_json(row) for row in page.rows],
        # 页头那两个数由 DTO 算好，前端不重算（免得两套口径）
        "unfinished": page.unfinished,
        "failed": page.failed,
    }


def run_page_json(page: RunPage) -> dict:
    return {
        **run_json(page.run),
        # 没跑到结尾的轮次划不出时间窗：这时 calls 空着是"数不清"，不是"一次没调"
        "window_known": page.window_known,
        "calls": [call_json(call) for call in page.calls],
        "stats": [stat_json(stat) for stat in page.stats],
        "total_calls": page.total_calls,
    }


# ---------------------------------------------------------------- 画像

def profile_json(profile: ContactProfile) -> dict:
    """接口发出去的形状。

    **字段清单不在这里** —— 在 `application/dtos/payloads` 那一处（就是存进
    `payload` 列的那份）。这里只做三件展示上的事：加人话标签、把时间切到天、
    把"这个聊天跨多久"和"证据看了多久"分开摆。重列一遍数字就是第二套口径，
    两边迟早会分叉，而且不报错。
    """
    payload = profile_payload(profile)
    evidence = payload["evidence"]
    return {
        "session_id": profile.session_id,
        "display_name": profile.display_name,
        "is_group": profile.is_group,
        "version": profile.version,
        "updated_at": _iso(profile.updated_at),
        "confidence_label": profile.confidence_label,
        # 证据口径全是"已分析的"：事实只可能来自分析过的片段（见实体里的说明）
        "evidence": {
            "messages": evidence["messages"],
            "episodes": evidence["episodes"],
            "facts": evidence["facts"],
            "from": _day(profile.evidence_from),
            "to": _day(profile.evidence_to),
        },
        "chat": {
            "first_message_at": _day(profile.first_message_at),
            "last_message_at": _day(profile.last_message_at),
        },
        "basic_facts": [
            {
                "statement": fact.statement,
                "support": fact.support,
                "confidence_label": fact.confidence_label,
            }
            for fact in profile.basic_facts
        ],
        # 场景片段：数值原样取 payload（原始值 + 人话标签都给，见模块开头的口径），
        # 只有 `trend` 和 `scene` 两个机器值换成标签
        "scenes": [
            {
                **item,
                "label": scene_label(facet.scene),
                "trend": facet.trend_arrow,
                "confidence_label": facet.confidence_label,
            }
            for facet, item in zip(profile.scenes, payload["scenes"])
        ],
        "attitude": payload["attitude"],
        "stats": payload["stats"],
    }


def contact_brief_json(profile: ContactProfile) -> dict:
    """左栏和联系人列表要的那几行 —— 不把整张画像发过去。

    **直接读实体**，不先序列化整份再挑字段：列表一页 50 个人，以前每个人都要
    走一遍 `profile_json`（把场景、统计、证据全拼一遍）再把九成交给垃圾回收。
    """
    return {
        "session_id": profile.session_id,
        "display_name": profile.display_name,
        "is_group": profile.is_group,
        "version": profile.version,
        "updated_at": _iso(profile.updated_at),
        "confidence_label": profile.confidence_label,
        "evidence_messages": profile.evidence_messages,
        "evidence_facts": profile.evidence_facts,
        # 左栏那份清单上要能一眼看出"谁那儿还有语音没转写"（这是个待办）
        "untranscribed_voice": profile.stats.their_untranscribed_voice,
        # 列表上显示的第一条基础结论（没有就给空串，前端显示占位文案）
        "first_fact": profile.basic_facts[0].statement if profile.basic_facts else "",
    }


def user_profile_json(profile: UserProfile) -> dict:
    """我的默认画像（`refresh-user` 那一版）。

    **风格统计原样发原始值**（比率发 0.08 而不是 "8%"）：页面自己决定怎么显示，
    接口不替它排版 —— 跟别处一个规矩（见模块开头）。**字段清单在
    `application/dtos/payloads` 那一处**，这里只加人话标签、把口头禅那两列
    从 `[词, 次数]` 变成 `{text, count}`（多的在前 —— 后端已经排好了，前端不再排）。
    """
    payload = user_payload(profile)
    style = payload["style"]
    return {
        "version": profile.version,
        "updated_at": _iso(profile.updated_at),
        "confidence": profile.confidence,
        "confidence_label": profile.confidence_label,
        "contacts_analyzed": payload["contacts_analyzed"],
        "facts_used": payload["facts_used"],
        "style": {
            **style,
            "particles": [{"text": w, "count": n} for w, n in style["particles"]],
            "phrases": [{"text": w, "count": n} for w, n in style["phrases"]],
        },
        "traits": [
            {**item, "confidence_label": trait.confidence_label}
            for trait, item in zip(profile.traits, payload["traits"])
        ],
        "boundaries": payload["boundaries"],
        # 每条 tone 里的 avg_length 可能是 None（这类关系下算不出句长，见 payloads）
        "tones": payload["tones"],
    }


def attitude_json(profile: ContactProfile) -> dict | None:
    """我**对这个联系人**的看法 —— 就是关系卡上那一段。

    全局画像回答"我是什么样的人"，这一条回答"我对他是什么样"。它的出处只有
    关系卡（`ContactProfile.attitude`）：卡还没到重渲日子时，这里自然也是上一版，
    跟联系人页看到的是同一份东西。没有态度那段的卡直接略过（旧版本卡可能没有）。
    """
    attitude = profile.attitude
    if attitude is None:
        return None
    return {
        "session_id": profile.session_id,
        "display_name": profile.display_name,
        "is_group": profile.is_group,
        "relationship": attitude.relationship,
        "closeness": attitude.closeness,
        "my_stance": attitude.my_stance,
        "my_typical_reply": attitude.my_typical_reply,
        "boundaries": list(attitude.boundaries),
        "open_loops": list(attitude.open_loops),
        "updated_at": _iso(profile.updated_at),
    }


def me_json(
    profile: UserProfile | None,
    attitudes: tuple[ContactProfile, ...] = (),
) -> dict:
    """`/api/me` 的整份。**一次都没跑过不是错误** —— 所以是 200 + `has_profile`
    为 false，不是 404：接口就在这儿，只是还没有数据。跟调用账的 `has_log`、
    任务流水的 `has_runs` 同一条规矩（"还没东西"和"接口坏了"得分得开，
    不然页面只会甩一句红字）。

    `attitudes` 是**每个联系人的关系卡**（只要态度那一段）—— 我的画像那一页
    要能一眼看到"我对每个人分别是什么看法"，不用挨个点进联系人页。
    我的画像一版都没有时也照样发：那是两张独立的卡，一张空着不代表另一张没有。
    """
    return {
        "has_profile": profile is not None,
        "profile": None if profile is None else user_profile_json(profile),
        "attitudes": [
            item for p in attitudes if (item := attitude_json(p)) is not None
        ],
    }


def fact_json(fact: Fact) -> dict:
    return {
        "statement": fact.statement,
        "category": fact.category.value,
        "subject": fact.subject.value,
        "scene": scene_label(fact.scene),
        "observed_at": _day(fact.observed_at),
        "extracted_at": _iso(fact.extracted_at),
        "model": fact.model,
    }


def diff_json(item: FieldDiff) -> dict:
    return {"label": item.label, "before": item.before, "after": item.after, "kind": item.kind}


def version_json(item: ProfileVersionRef) -> dict:
    return {"version": item.version, "updated_at": _iso(item.updated_at)}


def chain_json(step: ChainStep) -> dict:
    return {
        "at": _iso(step.at),
        "kind": step.kind,
        "title": step.title,
        "detail": step.detail,
        "tone": step.tone,
    }


def contact_page_json(page: ContactPage, chain: tuple[ChainStep, ...]) -> dict:
    previous = page.previous
    return {
        "profile": profile_json(page.profile),
        "latest_version": page.latest.version if page.latest else page.profile.version,
        "is_latest": page.is_latest,
        "previous": None if previous is None else version_json(
            ProfileVersionRef(version=previous.version, updated_at=previous.updated_at)
        ),
        "diff": [diff_json(item) for item in page.diff],
        "new_facts": [fact_json(fact) for fact in page.new_facts],
        "pending_facts": [fact_json(fact) for fact in page.pending_facts],
        "versions": [version_json(item) for item in page.versions[:VERSION_PILLS]],
        "calls": [call_json(call) for call in page.calls],
        "total_calls": page.total_calls,
        "chain": [chain_json(step) for step in chain],
    }
