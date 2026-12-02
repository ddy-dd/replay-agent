// 一轮任务读出来的那几件事：跑完没有、干成没有、干了什么。
//
// `detail` 是**原样存的 JSON**，形状由入口（kind）决定 —— daily 存的就是 daily
// 那份报告的字段名（见后端 `run_detail`），reply / eval 各存各的。所以这里一个入口
// 认一样，认不出就说认不出（页面显示原文），**不半猜半补**：少一个字段就少说一句话，
// 别把"没有"说成"是 0"。

import { fmtPct } from './format'
// `ToolLineInput` 是工具那几行的形状（`steps.tsx` 里定的，摆和读共用一份）
import type { ToolLineInput } from './components/steps'
import type {
  DailyReport,
  ParseTrace,
  RouteTrace,
  EvalReport,
  JobRun,
  ReplyReport,
  TravelBriefPart,
  TravelMaterial,
  TravelDay,
  TravelIssue,
  TravelMapPart,
  TravelPlanPart,
  AgentReport,
  AgentToolCall,
  TravelReport,
  TravelStop,
  TravelTripPart,
  TravelValidation,
  WeeklyReport,
} from './types'

export type RunState = 'done' | 'error' | 'warning'

/** 状态点的颜色。 */
export function runState(run: JobRun): RunState {
  if (!run.finished) return 'warning' // 没跑到结尾 —— 不是崩了，但绝不是没事
  if (declinedRun(run)) return 'warning' // 有意不跑（群聊、名字撞车、没认人）—— 不是炸了
  if (!run.ok) return 'error'
  return trouble(run) ? 'warning' : 'done'
}

/**
 * 入口**主动停下来**的原因（`detail.entry_blocked`）。
 *
 * 旅游没认人 / 没配 key / 没配地图、Agent 一个子 Agent 都没装 —— 这些是
 * "这一版就不该往下走"，不是异常。后端把它们写在 `entry_blocked` 里，
 * 页面据此挂黄点、说人话，而不是红点「跑着炸了」。
 */
export function entryBlockedReason(run: JobRun): string {
  const detail = run.detail as Record<string, unknown>
  const value = detail.entry_blocked
  if (typeof value === 'string') return value
  // 老行（加这个标记之前跑的）：旅游入口级提前返回只有 asked/name、没有材料形状，
  // 那时候原因写在 error 里。照这个形状认一次，别让它们一直显示成"跑着炸了"。
  if (
    run.kind === 'travel'
    && typeof detail.asked === 'string'
    && detail.asked_for === undefined
    && run.error
  ) {
    return run.error
  }
  return ''
}

/** 状态那句话。**「跑完了」和「干成了」分开说** —— 混成一句就会把"跑了但没配 key"
 *  说成"没事"。 */
export function runStateText(run: JobRun): string {
  if (run.error) {
    const blocked = entryBlockedReason(run)
    if (blocked) return `没往下走（这是有意的）：${blocked}`
    return declinedRun(run)
      ? '没给建议：这条路这一版走不通（原因写在下面那行）'
      : '跑着炸了（炸在哪见下面那行）'
  }
  if (!run.finished) return '没跑到结尾（被 kill / 机器睡了 / 进程被重启）'
  return trouble(run) ? '跑完了，但活儿没干成（见下面的报告）' : '跑完了，没崩'
}

/**
 * 这一轮的 `error` 是「有意不跑」，不是「炸了」。
 *
 * 回复链上有两种**主动收手**：群聊不给建议、名字同时匹配到好几个会话（宁可问一句
 * 也不猜错人）。**现在这两条都不写 `error`**（只在 detail 里留原因）—— 这个判断
 * 是给改之前的老行留的：那时候它们把原因写进了 `error`，拿红点说"跑着炸了"
 * 是句假话。新行没有 error，这条分支自然不触发。
 *
 * 入口级提前返回（旅游没认人 / 没配 key、Agent 没装工具）会写 `entry_blocked`，
 * 那一种也不该是红点。
 */
function declinedRun(run: JobRun): boolean {
  // `error` 空着就没什么可"有意不跑"的 —— 少了这一句，一次正常的问答会跟它撞上
  // （`"" === ""` 是真的），好端端的一轮被说成"这条路走不通"。
  if (!run.error) return false
  if (entryBlockedReason(run)) return true
  const travel = travelReport(run)
  if (travel !== null) {
    // 旅游那两种主动收手：名字撞车、库里没这个人（原因现在也存进 detail 了）
    return (
      travel.material.blocked_reason === run.error || travel.material.candidates.length > 0
    )
  }
  const reply = replyReport(run)
  if (reply === null) return false
  return reply.blocked_reason === run.error || reply.candidates.length > 0
}

/** 列表上那一行人话。 */
export function runSummary(run: JobRun): string {
  if (run.error) return entryBlockedReason(run) || run.error
  if (!run.finished) return '只留下一行「开始了」—— 没跑到结尾'
  const agent = agentReport(run)
  if (agent !== null) return agentSummary(agent)
  const travel = travelReport(run)
  if (travel !== null) return travelSummary(travel)
  const reply = replyReport(run)
  if (reply !== null) return replySummary(reply)
  const evaluation = evalReport(run)
  if (evaluation !== null) return evalSummary(evaluation)
  const generic = genericSummary(run)
  if (generic !== null) return generic
  const report = dailyReport(run)
  if (report === null) {
    return Object.keys(run.detail).length > 0
      ? `这个入口（${run.kind}）没有专门的报告页，点进去看原文`
      : '这一轮没留下报告'
  }
  const parts = [`底册 ${report.book_total} 人`, `名单 ${report.recent.length} 人`]
  if (report.newcomers.length > 0) parts.push(`新加 ${report.newcomers.length}`)
  if (report.probed > 0) parts.push(`探了 ${report.probed} 人`)
  // `?? null`：键在不在由下面的 dailyReport 把关，这里只是别让 `undefined`
  // 混过去（`undefined !== null` 是真的，会一路走到 `refresh.xxx` 上）
  const refresh = report.refresh ?? null
  if (refresh !== null) parts.push(`分析 ${refresh.episodes_analyzed} 片段`, `欠 ${refresh.backlog}`)
  if (report.llm_missing) parts.push('没配 key，没建画像')
  return parts.join(' · ')
}

function channelLabel(channel: string): string {
  if (channel === 'wecom') return '企微'
  if (channel === 'openclaw') return 'OpenClaw'
  return channel
}

function replySummary(reply: ReplyReport): string {
  const parts: string[] = []
  if (reply.channel) parts.push(`入口 ${channelLabel(reply.channel)}`)
  parts.push(`问了 ${reply.contact}${reply.is_group ? '（群）' : ''}`)
  if (reply.said) parts.push(`「${reply.said}」`)
  if (reply.suggestions.length > 0) parts.push(`给了 ${reply.suggestions.length} 条`)
  if (reply.refusal) {
    parts.push(reply.suggestions.length > 0 ? '它对某个说法有意见' : '它没写，只说明了原因')
  }
  if (reply.blocked_reason) parts.push(`没给：${reply.blocked_reason}`)
  // 「名字撞车，等你选」是**有意的收尾**（`blocked_reason` 是空串、候选在 candidates 里），
  // 不能跟"模型什么都没回来"说成一句话（2026-11-02 修）
  else if (reply.candidates.length > 0) parts.push('名字撞车，等你选')
  else if (reply.suggestions.length === 0 && !reply.refusal) parts.push('一条都没写出来')
  return parts.join(' · ')
}

/**
 * 旅游那一轮的一行人话。
 *
 * **"没归纳"和"归纳了没结论"要分开说**：`--evidence-only` 那一轮压根没让模型看过
 * （`brief === null`），而"读了材料说没依据"是模型真读过的结论 —— 混成一句，看的人
 * 会以为模型坏了。
 */
function travelSummary(report: TravelReport): string {
  const material = report.material
  if (material.candidates.length > 0) {
    return `没跑：名字撞车（${material.candidates.length} 个候选，一个都没敢猜）`
  }
  if (material.blocked_reason) return `没跑：${material.blocked_reason}`
  if (report.plan !== undefined) {
    // **排了行程的那一轮**：摘要按行程说（材料多少条在详情里，这里说的是结果）
    const plan = report.plan
    const bits = [`${plan.destination || '行程'} ${plan.days.length} 天`]
    if (plan.stop_count) bits.push(`${plan.stop_count} 个点`)
    if (report.repair_kept) bits.push('按要求改过一版')
    const high = report.validation ? report.validation.issues.filter((i) => i.severity === 'high').length : 0
    if (high > 0) bits.push(`${high} 条要改`)
    else if (report.validation?.ok) bits.push('校验过了')
    return bits.join(' · ')
  }
  const parts = [`问了 ${material.contact || material.asked_for}`]
  parts.push(`材料 ${material.evidence.length} 条`)
  if (report.brief === null) {
    parts.push('只攒了材料，没让模型看过')
    return parts.join(' · ')
  }
  const brief = report.brief
  if (brief.failed) parts.push('模型没读成')
  if (brief.destinations.length > 0) {
    const guessed = brief.destinations.filter((item) => item.confidence !== 'known').length
    parts.push(`想去 ${brief.destinations.length} 个地方${guessed > 0 ? `（${guessed} 个是猜的）` : ''}`)
  }
  if (brief.preferences.length > 0) parts.push(`偏好 ${brief.preferences.length} 条`)
  if (brief.constraints.length > 0) parts.push(`约束 ${brief.constraints.length} 条`)
  if (brief.unknown.length > 0) parts.push(`没依据 ${brief.unknown.length} 条`)
  if (brief.destinations.length === 0 && brief.preferences.length === 0
      && brief.constraints.length === 0 && !brief.failed) {
    parts.push('读了材料，说这里头没依据')
  }
  return parts.join(' · ')
}

function evalSummary(report: EvalReport): string {
  if (report.blocked_reason) return report.blocked_reason
  if (report.samples.length === 0) return '一条样本都没抽到（历史太短？）'
  if (report.dry_run) return `只抽了 ${report.samples.length} 道题，没跑模型`
  const parts = [
    `命中 ${report.hits}/${report.scored}（${fmtPct(report.hit_rate)}）`,
    `平均 ${report.mean_score} 分`,
  ]
  if (report.blind > 0) parts.push(`空心题 ${report.blind}`)
  if (report.unscored > 0) parts.push(`没评上分 ${report.unscored}`)
  if (report.failed > 0) parts.push(`没跑成 ${report.failed}`)
  return parts.join(' · ')
}

function clipText(text: string, limit: number): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > limit ? `${flat.slice(0, limit - 1)}…` : flat
}

/**
 * 其余入口（chat / memory / profile / weekly）的一行人话 —— 它们没有专门的报告页，
 * 但列表上**不该只剩一句"这一版页面还不认识"**：这几个字段是稳定的。
 * 字段缺了就不说那一段（不把 `undefined` 当 0）。
 */
function genericSummary(run: JobRun): string | null {
  const detail = run.detail as Record<string, unknown>
  const text = (key: string): string => typeof detail[key] === 'string' ? detail[key] as string : ''
  const count = (key: string): number | null => typeof detail[key] === 'number' ? detail[key] as number : null

  if (run.kind === 'chat') {
    const answer = text('answer')
    if (answer) return `答：${clipText(answer, 44)}`
    const question = text('question')
    return question ? `问：${clipText(question, 44)}` : '闲聊了一句'
  }
  if (run.kind === 'memory') {
    const parts: string[] = []
    const who = text('contact')
    if (who) parts.push(`查 ${who}`)
    const question = text('question')
    if (question) parts.push(`「${clipText(question, 24)}」`)
    const answer = text('answer')
    if (answer) parts.push(`答：${clipText(answer, 40)}`)
    return parts.length > 0 ? parts.join(' · ') : null
  }
  if (run.kind === 'profile') {
    const command = text('command') || 'profile'
    const contacts = count('contacts_refreshed')
    const facts = count('facts_saved')
    const parts = [command]
    if (contacts !== null) parts.push(`刷了 ${contacts} 人`)
    if (facts !== null) parts.push(`新增 ${facts} 条事实`)
    return parts.join(' · ')
  }
  if (run.kind === 'weekly') {
    const sessions = count('sessions_synced')
    const saved = count('messages_saved')
    const moved = count('moved')
    // 2026-11-02 起 weekly 还渲两张卡。不写进这一行的话，日志流上看着仍然是
    // "只同步、只算热度"—— 而那正是这一轮真正花钱的活。
    const composed = count('composed')
    const mine = count('user_profile_version')
    const parts: string[] = []
    if (sessions !== null) parts.push(`同步 ${sessions} 个会话`)
    if (saved !== null) parts.push(`新入库 ${saved} 条`)
    if (moved !== null) parts.push(`状态动了 ${moved} 人`)
    if (composed !== null) parts.push(`渲卡 ${composed} 人`)
    if (mine !== null && mine > 0) parts.push(`我的画像 v${mine}`)
    return parts.length > 0 ? parts.join(' · ') : null
  }
  return null
}

/**
 * 跑完了、但活儿没干成。这是**为什么 `ok` 单独一个字段不够**的那部分：
 *
 * - 没配 key：底册更新了，画像建不了（后端退 2）；
 * - 碰了片段却一个都没跑成：key 失效 / 配额用尽 / 模型名写错（后端退 3）。
 *
 * 认不出的入口一律当"没事"：不知道的事别替它报警。
 */
function trouble(run: JobRun): boolean {
  const travel = travelReport(run)
  if (travel !== null) {
    // 只有"模型没读成"（超时 / 返回不合法）算没干成。"材料里没依据"是**有意的结论**，
    // "只攒了材料"是 `--evidence-only` 故意不调模型 —— 两个都不报警。
    return travel.brief !== null && travel.brief.failed
  }
  const reply = replyReport(run)
  if (reply !== null) {
    // 一条建议都没写、也没说明、也没有"等你选"的候选 = 模型那边什么都没回来
    // （有说明 / 名字撞车都是有意的结果，不算）
    return (
      !reply.blocked_reason &&
      reply.suggestions.length === 0 &&
      !reply.refusal &&
      reply.candidates.length === 0
    )
  }
  const evaluation = evalReport(run)
  if (evaluation !== null) {
    if (evaluation.blocked_reason) return true
    if (evaluation.dry_run) return false // 故意只抽题，本来就不跑模型
    if (evaluation.samples.length === 0) return true
    // 跑了、却一条都没跑成（没有候选、还有错）—— 跟 daily 那条一个形状
    return evaluation.scored === 0 && evaluation.failed > 0
  }
  const report = dailyReport(run)
  if (report === null) return false
  if (report.llm_missing) return true
  const refresh = report.refresh ?? null
  if (refresh === null) return false
  return refresh.episodes_analyzed === 0 && refresh.episodes_failed > 0
}

/** 视图会碰的字段，一个都不能缺（缺了整份就当认不出来）。 */
const FIELDS = [
  'recent', 'newcomers', 'skipped_contacts', 'probe_failed', 'warnings',
] as const

const NUMBERS = [
  'book_total', 'recent_days', 'probed', 'probe_found', 'probe_empty',
  'probed_remaining', 'user_profile_version',
] as const

/** 画像那一步（`refresh`）自己要碰的字段。`null` 是"这轮没跑画像"，不算缺。 */
const REFRESH_NUMBERS = [
  'contacts_refreshed', 'episodes_analyzed', 'facts_saved', 'episodes_failed', 'backlog',
] as const

/**
 * `refresh` 那一坨够不够用。
 *
 * 顶层的名单管不到里面：`refresh` 在、`results` 不在，照样能过顶层那道关，
 * 然后死在 `refresh.results.length` 上。这里连**每个联系人那行**的 `warnings`
 * 都查 —— 视图对它是 `.map()`，缺了就是当场炸。
 */
function wholeRefresh(value: unknown): boolean {
  if (value === null) return true // 报告里明写着"这轮没跑画像"
  if (typeof value !== 'object') return false
  const item = value as Record<string, unknown>
  if (!REFRESH_NUMBERS.every((key) => typeof item[key] === 'number')) return false
  if (!Array.isArray(item.results)) return false
  return item.results.every((row) => {
    if (row === null || typeof row !== 'object') return false
    const one = row as Record<string, unknown>
    return typeof one.session_id === 'string' && Array.isArray(one.warnings)
  })
}

/**
 * 认得出这是 daily 那份报告就用它，认不出就给 null（页面退回去显示原文）。
 *
 * 认的标准是**视图要碰的字段一个都不缺** —— 不是"有几个像的字段就算"。半份报告
 * 照样能算，算出个 `undefined` 混进去就成了空字符串或者 `NaN`，而它看着是真的；
 * 宁可说"这份我不认识"。老的一版少写几个键、将来多写几个键，都落在这里。
 */
export function dailyReport(run: JobRun): DailyReport | null {
  if (run.kind !== 'daily') return null
  const detail = run.detail as Partial<DailyReport>
  const whole = FIELDS.every((key) => Array.isArray(detail[key]))
    && NUMBERS.every((key) => typeof detail[key] === 'number')
    && typeof detail.llm_missing === 'boolean'
    && wholeRefresh(detail.refresh)
  return whole ? (detail as DailyReport) : null
}

// ---------------------------------------------------------------- 回复 / 评测

const REPLY_STRINGS = [
  'asked_for', 'contact', 'session_id', 'said', 'basis', 'basis_label', 'refusal',
  'model', 'blocked_reason',
] as const
const REPLY_NUMBERS = [
  'elapsed_ms', 'waiting', 'context', 'profile_version', 'user_profile_version',
] as const
const REPLY_FLAGS = ['is_group', 'known'] as const
const REPLY_LISTS = ['warnings', 'candidates'] as const

/** 一次「我该怎么回」的报告。认不出（老版本、字段残缺）就给 null，页面退回去显示原文。 */
export function replyReport(run: JobRun): ReplyReport | null {
  if (run.kind !== 'reply') return null
  const detail = run.detail as Partial<ReplyReport>
  const whole = REPLY_STRINGS.every((key) => typeof detail[key] === 'string')
    && REPLY_NUMBERS.every((key) => typeof detail[key] === 'number')
    && REPLY_FLAGS.every((key) => typeof detail[key] === 'boolean')
    && REPLY_LISTS.every((key) => Array.isArray(detail[key]))
    // 候选是**对象数组**：只查 `Array.isArray` 挡不住 `[{}, {}]`，视图一碰
    // `s.why` 就是 undefined 混进页面（daily 那份 `wholeRefresh` 同一个教训）
    && (detail.suggestions ?? []).every(
      (item) => typeof item?.text === 'string' && typeof item?.why === 'string',
    )
  return whole ? (detail as ReplyReport) : null
}

const EVAL_STRINGS = [
  'contact', 'session_id', 'advisor_model', 'judge_model', 'usage', 'blocked_reason',
] as const
const EVAL_NUMBERS = [
  'elapsed_ms', 'scored', 'hits', 'hit_rate', 'mean_score',
  'refused', 'blind', 'unscored', 'failed',
] as const

/** 一条样本够不够用：视图要碰的每个字段都查（含 `score` 可以是 null）。 */
function wholeSample(row: unknown): boolean {
  if (row === null || typeof row !== 'object') return false
  const one = row as Record<string, unknown>
  return (
    typeof one.when === 'string'
    && typeof one.stimulus === 'string'
    && typeof one.actual === 'string'
    && typeof one.refusal === 'string'
    && typeof one.verdict === 'string'
    && typeof one.best === 'string'
    && typeof one.why === 'string'
    && typeof one.error === 'string'
    && typeof one.elapsed_ms === 'number'
    && typeof one.scored === 'boolean'
    && typeof one.blind === 'boolean'
    // 0~5 分，**没评上是 null**（不是 0）—— 0 分是"答得完全不沾边"，是另一回事
    && (one.score === null || typeof one.score === 'number')
    && Array.isArray(one.candidates)
    && one.candidates.every((item) => typeof item === 'string')
  )
}

/** 一轮评测的报告。 */
export function evalReport(run: JobRun): EvalReport | null {
  if (run.kind !== 'eval') return null
  const detail = run.detail as Partial<EvalReport>
  const whole = EVAL_STRINGS.every((key) => typeof detail[key] === 'string')
    && EVAL_NUMBERS.every((key) => typeof detail[key] === 'number')
    && typeof detail.dry_run === 'boolean'
    && Array.isArray(detail.skipped)
    && detail.skipped.every((item) => typeof item === 'string')
    && Array.isArray(detail.samples)
    && detail.samples.every(wholeSample)
  return whole ? (detail as EvalReport) : null
}

// ---------------------------------------------------------------- 旅游

const TRAVEL_STRINGS = ['asked_for', 'contact', 'session_id', 'request', 'retrieval'] as const
const TRAVEL_NUMBERS = ['days', 'scanned', 'facts_total', 'facts_indexed'] as const

function stringsOf(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
}

/** 一条证据够不够用：`score` 可以是 null（关键词那一路没算分），别的都得在。 */
function wholeEvidence(row: unknown): boolean {
  if (row === null || typeof row !== 'object') return false
  const one = row as Record<string, unknown>
  return (
    typeof one.source === 'string'
    && typeof one.who === 'string'
    && typeof one.date === 'string'
    && typeof one.text === 'string'
    && typeof one.ref === 'string'
    && (one.score === null || typeof one.score === 'number')
  )
}

function wholeQuoteList(value: unknown): boolean {
  return Array.isArray(value) && value.every((item) => typeof item === 'string')
}

function wholeDestination(row: unknown): boolean {
  if (row === null || typeof row !== 'object') return false
  const one = row as Record<string, unknown>
  return (
    typeof one.name === 'string'
    && typeof one.polarity === 'string'
    && typeof one.who === 'string'
    && typeof one.confidence === 'string'
    && typeof one.note === 'string'
    && wholeQuoteList(one.evidence)
  )
}

function wholeNote(row: unknown): boolean {
  if (row === null || typeof row !== 'object') return false
  const one = row as Record<string, unknown>
  return (
    typeof one.text === 'string'
    && typeof one.who === 'string'
    && typeof one.confidence === 'string'
    && wholeQuoteList(one.evidence)
  )
}

/**
 * 归纳出来的那半。**没有 `destinations` 就是没归纳过**（`--evidence-only` 那一轮），
 * 返回 null 是正常结果，不是"认不出"。
 */
function travelBriefPart(detail: Record<string, unknown>): TravelBriefPart | null | undefined {
  if (!Array.isArray(detail.destinations)) return null
  const whole = detail.destinations.every(wholeDestination)
    && Array.isArray(detail.preferences) && detail.preferences.every(wholeNote)
    && Array.isArray(detail.constraints) && detail.constraints.every(wholeNote)
    && wholeQuoteList(detail.unknown)
    && typeof detail.failed === 'boolean'
    && typeof detail.model === 'string'
    && typeof detail.elapsed_ms === 'number'
    && wholeQuoteList(detail.warnings)
  if (!whole) return undefined // 半份归纳 —— 整份都别认（页面显示原文）
  return {
    destinations: detail.destinations as TravelBriefPart['destinations'],
    preferences: detail.preferences as TravelBriefPart['preferences'],
    constraints: detail.constraints as TravelBriefPart['constraints'],
    unknown: detail.unknown as string[],
    failed: detail.failed as boolean,
    model: detail.model as string,
    elapsed_ms: detail.elapsed_ms as number,
    warnings: detail.warnings as string[],
  }
}

/**
 * 一轮旅游偏好。**两半分开认**：材料是每轮都有的，归纳只有调过模型才有。
 *
 * 材料里那三个键（`blocked_reason` / `candidates` / `warnings`）是后加的 —— 老行
 * 没有，补成空；别的键缺一个就整份不认（宁可显示原文，也别拿 `undefined` 当空串）。
 */
// ---------------------------------------------------------------- weekly

const WEEKLY_NUMBERS = [
  'sessions_synced', 'messages_fetched', 'messages_saved', 'skipped', 'checked', 'moved',
] as const

/** `[[名字, 原因], …]`。坏项丢掉，不半猜。 */
function pairList(raw: unknown): [string, string][] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((item): item is unknown[] => Array.isArray(item) && item.length >= 2)
    .map((item) => [String(item[0]), String(item[1])])
}

/**
 * weekly 那一轮（2026-11-02 起：同步 + 热度 + 渲卡）。
 *
 * 前半段（同步/热度）永远有；渲卡那几项只有 `--apply` 才写 —— 没有就是 `null`，
 * 页面说"这一轮没渲"，**不补 0**（补了就成了"渲了 0 个人"，那是另一句话）。
 */
export function weeklyReport(run: JobRun): WeeklyReport | null {
  if (run.kind !== 'weekly') return null
  const detail = run.detail as Record<string, unknown>
  if (!WEEKLY_NUMBERS.every((key) => typeof detail[key] === 'number')) return null
  if (typeof detail.applied !== 'boolean') return null
  return {
    sessions_synced: detail.sessions_synced as number,
    messages_fetched: detail.messages_fetched as number,
    messages_saved: detail.messages_saved as number,
    skipped: detail.skipped as number,
    checked: detail.checked as number,
    moved: detail.moved as number,
    applied: detail.applied,
    errors: pairList(detail.errors),
    sync_error: typeof detail.sync_error === 'string' ? detail.sync_error : '',
    composed: typeof detail.composed === 'number' ? detail.composed : null,
    compose_unchanged:
      typeof detail.compose_unchanged === 'number' ? detail.compose_unchanged : null,
    composed_names: Array.isArray(detail.composed_names)
      ? detail.composed_names.map((name) => String(name))
      : [],
    user_profile_version:
      typeof detail.user_profile_version === 'number' ? detail.user_profile_version : null,
    user_composed: detail.user_composed === true,
  }
}

/**
 * 这一轮是「用户说不去了，把这一趟清掉」（2026-11-02）。
 *
 * 那种轮次只写 `trip: {cancelled: true}` 和路由那一小段，**没有材料也没有行程** ——
 * `travelReport` 按"材料齐不齐"认，于是认不出来，详情页就落到原始 json 上。
 * 它不是异常，是一句有意的结论，单独给一张卡说清楚。
 */
export function travelCancelled(run: JobRun): boolean {
  if (run.kind !== 'travel') return false
  const detail = run.detail as Record<string, unknown>
  const trip = detail.trip
  if (!trip || typeof trip !== 'object') return false
  return (trip as Record<string, unknown>).cancelled === true
}

export function travelReport(run: JobRun): TravelReport | null {
  if (run.kind !== 'travel') return null
  const detail = run.detail as Record<string, unknown>
  const materialWhole = TRAVEL_STRINGS.every((key) => typeof detail[key] === 'string')
    && TRAVEL_NUMBERS.every((key) => typeof detail[key] === 'number')
    && typeof detail.known === 'boolean'
    && Array.isArray(detail.evidence)
    && detail.evidence.every(wholeEvidence)
  if (!materialWhole) return null

  const brief = travelBriefPart(detail)
  if (brief === undefined) return null

  const material: TravelMaterial = {
    asked_for: detail.asked_for as string,
    contact: detail.contact as string,
    session_id: detail.session_id as string,
    known: detail.known as boolean,
    request: detail.request as string,
    days: detail.days as number,
    retrieval: detail.retrieval as string,
    scanned: detail.scanned as number,
    facts_total: detail.facts_total as number,
    facts_indexed: detail.facts_indexed as number,
    evidence: detail.evidence as TravelMaterial['evidence'],
    blocked_reason: typeof detail.blocked_reason === 'string' ? detail.blocked_reason : '',
    candidates: stringsOf(detail.candidates),
    warnings: stringsOf(detail.warnings),
  }
  return {
    material,
    brief,
    ...travelPlanParts(detail),
    trip: travelTripPart(detail.trip),
    trip_warnings: stringsOf(detail.trip_warnings),
  }
}

/**
 * 这一趟的短期记忆（`detail.trip`）。
 *
 * **结构不对就当没有**（老 run 本来也没这一段）—— 但这里比行程那段宽松：
 * 它只是几行提示，读歪了不会让人以为"排好了"。`cancelled` 那条只有字段
 * 一个 `cancelled: true`，所以 `slots` / `turns` 都允许缺。
 */
function travelTripPart(raw: unknown): TravelTripPart | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const data = raw as Record<string, unknown>
  if (data.cancelled === true) {
    return { slots: '', turns: 0, restarted: false, has_plan: false, cancelled: true }
  }
  if (typeof data.slots !== 'string' || typeof data.turns !== 'number') return undefined
  return {
    slots: data.slots,
    turns: data.turns,
    restarted: data.restarted === true,
    has_plan: data.has_plan === true,
    cancelled: false,
  }
}

/**
 * 行程那几段（`plan` / `validation` / `repaired` / `map`）。
 *
 * **结构不对就整段不认**（`days` 不是数组之类），页面照老样子只摆材料 ——
 * 半份行程比没有更危险：看着像"排好了"，其实是读歪了。单个点坏掉只跳过那一个
 * （一个少字段的点不该让整天的行程消失）。
 */
function travelPlanParts(detail: Record<string, unknown>): {
  plan?: TravelPlanPart
  validation?: TravelValidation
  repaired?: TravelValidation
  repair_kept?: boolean
  map?: TravelMapPart
  map_provider?: string
} {
  const plan = travelPlanOf(detail.plan)
  if (plan === undefined) return {}
  return {
    plan,
    validation: travelValidationOf(detail.validation),
    repaired: travelValidationOf(detail.repaired),
    repair_kept: detail.repair_kept === true,
    map: travelMapOf(detail.map),
    map_provider: typeof detail.map_provider === 'string' ? detail.map_provider : '',
  }
}

function travelPlanOf(raw: unknown): TravelPlanPart | undefined {
  if (!isRecord(raw) || !Array.isArray(raw.days)) return undefined
  const days: TravelDay[] = []
  for (const item of raw.days) {
    if (!isRecord(item) || typeof item.day !== 'number') continue
    days.push({
      day: item.day,
      date: textOf(item.date),
      area: textOf(item.area),
      stay: textOf(item.stay),
      note: textOf(item.note),
      busy_minutes: numberOrZero(item.busy_minutes),
      stops: travelStopsOf(item.stops),
    })
  }
  return {
    origin: textOf(raw.origin),
    destination: textOf(raw.destination),
    budget: textOf(raw.budget),
    assumptions: stringsOf(raw.assumptions),
    unknown: stringsOf(raw.unknown),
    failed: raw.failed === true,
    days,
    stop_count: numberOrZero(raw.stop_count),
  }
}

function travelStopsOf(raw: unknown): TravelStop[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter(isRecord)
    .filter((item) => typeof item.name === 'string' && item.name.trim() !== '')
    .map((item) => ({
      name: item.name as string,
      kind: textOf(item.kind),
      arrive: textOf(item.arrive),
      visit_minutes: numberOrZero(item.visit_minutes),
      travel_minutes: numberOrZero(item.travel_minutes),
      travel_mode: textOf(item.travel_mode),
      open_time: textOf(item.open_time),
      price: textOf(item.price),
      note: textOf(item.note),
    }))
}

function travelValidationOf(raw: unknown): TravelValidation | undefined {
  if (!isRecord(raw) || !Array.isArray(raw.issues)) return undefined
  const issues: TravelIssue[] = raw.issues.filter(isRecord).map((item) => ({
    code: textOf(item.code),
    severity: item.severity === 'high' ? 'high' : 'low',
    day: numberOrZero(item.day),
    message: textOf(item.message),
    hint: textOf(item.hint),
  }))
  const checks: Record<string, number> = {}
  if (isRecord(raw.checks)) {
    for (const [key, value] of Object.entries(raw.checks)) {
      if (typeof value === 'number') checks[key] = value
    }
  }
  return { ok: raw.ok === true, checks, issues }
}

function travelMapOf(raw: unknown): TravelMapPart | undefined {
  if (!isRecord(raw)) return undefined
  const calls: Record<string, number> = {}
  if (isRecord(raw.calls)) {
    for (const [key, value] of Object.entries(raw.calls)) {
      if (typeof value === 'number') calls[key] = value
    }
  }
  return {
    calls,
    errors: stringsOf(raw.errors),
    routes: Array.isArray(raw.routes) ? raw.routes.length : 0,
    pois: Array.isArray(raw.pois) ? raw.pois.length : 0,
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function textOf(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function numberOrZero(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

// ---------------------------------------------------------------- 主 Agent

/**
 * 主 Agent 那一轮（`kind="agent"`）。
 *
 * **两件事分开看**：它自己答的（`delegated` 空），还是把活派下去了（`delegated` 有名字）——
 * 后者底下还有子 Agent 自己的 `job_run` 行，这一页只看得到"派了谁、它回了什么"。
 * `tool_calls[].digest` 就是主 Agent 当时看到的那份结论，用来核对"它有没有照抄"。
 */
export function agentReport(run: JobRun): AgentReport | null {
  if (run.kind !== 'agent') return null
  const detail = run.detail as Record<string, unknown>
  if (typeof detail.answer !== 'string') return null
  const calls = Array.isArray(detail.tool_calls)
    ? detail.tool_calls.filter(isRecord).map(agentCallOf)
    : []
  const answered = isRecord(detail.answered)
    ? {
        question: textOf(detail.answered.question),
        original: textOf(detail.answered.original),
        asks: numberOrZero(detail.answered.asks),
      }
    : undefined
  return {
    input: textOf(detail.input),
    answer: detail.answer,
    question: textOf(detail.question),
    options: stringsOf(detail.options),
    answered,
    trip_note: typeof detail.trip_note === 'string' ? detail.trip_note : undefined,
    delegated: stringsOf(detail.delegated),
    failed: detail.failed === true,
    reason: textOf(detail.reason),
    model: textOf(detail.model),
    elapsed_ms: numberOrZero(detail.elapsed_ms),
    rounds: numberOrZero(detail.rounds),
    warnings: stringsOf(detail.warnings),
    tool_calls: calls,
  }
}

function agentCallOf(raw: Record<string, unknown>): AgentToolCall {
  return {
    name: textOf(raw.name),
    arguments: isRecord(raw.arguments) ? raw.arguments : {},
    digest: textOf(raw.digest),
    error: textOf(raw.error),
    refused: textOf(raw.refused),
    elapsed_ms: numberOrZero(raw.elapsed_ms),
  }
}

function agentSummary(report: AgentReport): string {
  if (report.question) return `停下来问你：${report.question}`
  if (report.failed) return `没答成：${report.reason || '主助手没给出来'}`
  if (report.delegated.length === 0) return '自己答的（没派给子 Agent）'
  return `派了 ${report.delegated.join(' → ')}`
}

// ---------------------------------------------------------------- 按入口筛

/**
 * 只看某一类入口（`kind`）。**空串 = 全部**。
 *
 * 筛出来是空的就照实说"这几轮里没有" —— 不要退回全部：地址栏写着 `?kind=travel`
 * 却摆着一堆 daily，比空列表更让人糊涂。
 */
export function filterRuns(rows: JobRun[], kind: string): JobRun[] {
  if (!kind) return rows
  return rows.filter((run) => run.kind === kind)
}

/**
 * 这一页里有哪几种入口、各几轮。顺序按**第一次出现**排（也就是从新到旧）——
 * 按字母排的话，最常看的那类可能被挤到最后。
 */
export function runKindCounts(rows: JobRun[]): { kind: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const run of rows) counts.set(run.kind, (counts.get(run.kind) ?? 0) + 1)
  return [...counts.entries()].map(([kind, count]) => ({ kind, count }))
}


// ---------------------------------------------------------------- 入口读句的经过

/**
 * 入口那一档读这句话的经过（`detail.parse`）—— **回复链那张「③ 拆句」读的是同一份**。
 *
 * 认不出就给 null（页面不摆这一步），**不半猜半补**：字段缺一个就说明它不是我们
 * 认得的那个形状。
 */
export function entryParse(run: JobRun): ParseTrace | null {
  return readTrace<ParseTrace>(run, 'parse', ['source', 'model', 'error', 'note', 'name', 'focus'],
    (one) => typeof one.ok === 'boolean'
      && (one.data === null || typeof one.data === 'object'))
}

/** 入口判成了什么（`detail.route`）—— 回复链那张「② 路由」读的是同一份。 */
export function entryRoute(run: JobRun): RouteTrace | null {
  return readTrace<RouteTrace>(run, 'route', ['intent', 'source', 'reason'])
}

function readTrace<T>(
  run: JobRun,
  key: string,
  strings: string[],
  extra?: (one: Record<string, unknown>) => boolean,
): T | null {
  const value = (run.detail as Record<string, unknown>)[key]
  if (value === null || typeof value !== 'object') return null
  const one = value as Record<string, unknown>
  const whole = strings.every((field) => typeof one[field] === 'string')
    && (extra ? extra(one) : true)
  return whole ? (value as T) : null
}


/**
 * 这一轮模型自己发起的工具调用（`detail.tool_calls`）。
 *
 * **两种 trace 形状都收**：回复链那份 `returned` 是条数（number），闲聊 / 搜记忆
 * 那两份是工具回的原文（string）。缺字段的整条丢掉 —— 宁可少摆一行，也别拿
 * `undefined` 当 0 显示。
 */
export function runToolCalls(run: JobRun): ToolLineInput[] {
  const raw = (run.detail as Record<string, unknown>).tool_calls
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is ToolLineInput => {
    if (item === null || typeof item !== 'object') return false
    const one = item as Record<string, unknown>
    return (
      typeof one.round === 'number'
      && typeof one.name === 'string'
      && typeof one.elapsed_ms === 'number'
      && typeof one.error === 'string'
      && (typeof one.returned === 'number' || typeof one.returned === 'string')
    )
  })
}
