// 后端发过来的形状。字段名跟 Python 那边**一一对应**（见 src/interfaces/web/api.py），
// 不在这里改叫法 —— 页面上看到 `evidence_facts`，去库里搜 `evidence_facts` 就能对上。
//
// 时间一律是本地时间的字符串：`2026-10-14 22:31:05`（日期是 `2026-10-14`）。
// 别拿 `new Date(...)` 去解析它：不同浏览器对不带时区的这种串给的结果不一样。

export type CallRecord = {
  at: string
  purpose: string
  /** 空的 = 公共（不属于某个联系人），见后端 CallRecord.contact */
  contact: string
  model: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cache_hit_tokens: number
  /** 真花钱的那部分：prompt 里没命中缓存的部分 */
  cache_miss_tokens: number
  elapsed_ms: number
  ok: boolean
  error: string
  prompt: string
  response: string
}

export type CallStat = {
  purpose: string
  calls: number
  failed: number
  total_tokens: number
  cache_hit_tokens: number
  cache_miss_tokens: number
  hit_rate: number
}

export type DayBucket = { day: string; calls: number; tokens: number }

export type Filters = {
  purpose: string
  contact: string
  failed: boolean
  days: number
  limit: number
  offset: number
  filtered: boolean
  /** 后端算好的人话描述（"用途 extract:* ・ 最近 3 天"），页头原样显示 */
  describe: string
}

export type LogPage = {
  has_log: boolean
  filters: Filters
  rows: CallRecord[]
  stats: CallStat[]
  days: DayBucket[]
  purposes: string[]
  total: number
  overall_total: number
  tokens: number
  failed: number
  has_more: boolean
  has_previous: boolean
  page_label: string
  next_offset: number
}

export type ContactBrief = {
  session_id: string
  display_name: string
  is_group: boolean
  version: number
  updated_at: string
  confidence_label: string
  evidence_messages: number
  evidence_facts: number
  first_fact: string
  /** 对方还没转写的语音条数（点开那个聊天，微信转完下次同步就补上了） */
  untranscribed_voice: number
}

export type BasicFact = { statement: string; support: number; confidence_label: string }

export type SceneFacet = {
  label: string
  description: string
  my_response: string
  notes: string[]
  weight: number
  trend: string
  message_count: number
  recent_count: number
  fact_count: number
  confidence_label: string
}

export type Attitude = {
  relationship: string
  closeness: string
  my_stance: string
  my_typical_reply: string
  boundaries: string[]
  open_loops: string[]
}

export type ProfileStats = {
  messages: number
  my_messages: number
  their_messages: number
  my_avg_length: number
  their_avg_length: number
  my_emoji_rate: number
  my_short_reply_ratio: number
  their_opaque_ratio: number
  their_untranscribed_voice: number
  /** 那些语音在哪儿：本地时间串，页面只切片显示。老版本画像里可能是空的 */
  their_untranscribed_voice_at: string[]
}

export type Profile = {
  session_id: string
  display_name: string
  is_group: boolean
  version: number
  updated_at: string
  confidence_label: string
  /** 全是「已分析片段」的口径，不是整个聊天 */
  evidence: { messages: number; episodes: number; facts: number; from: string; to: string }
  /** 整个聊天的跨度（不是证据） */
  chat: { first_message_at: string; last_message_at: string }
  basic_facts: BasicFact[]
  scenes: SceneFacet[]
  attitude: Attitude | null
  stats: ProfileStats
}

export type FactRow = {
  statement: string
  category: string
  subject: string
  scene: string
  observed_at: string
  extracted_at: string
  model: string
}

export type DiffItem = {
  label: string
  before: string
  after: string
  /** changed（改过）/ added（新增）/ removed（消失） */
  kind: 'changed' | 'added' | 'removed'
}

export type VersionRef = { version: number; updated_at: string }

export type ChainStep = {
  at: string
  kind: string
  title: string
  detail: string
  /** done / info / warning / error / idle —— 决定那个小圆点的颜色 */
  tone: string
}

export type ContactPage = {
  profile: Profile
  latest_version: number
  is_latest: boolean
  previous: VersionRef | null
  diff: DiffItem[]
  new_facts: FactRow[]
  pending_facts: FactRow[]
  versions: VersionRef[]
  calls: CallRecord[]
  total_calls: number
  chain: ChainStep[]
}

/**
 * 一轮任务。`detail` 是**这一轮自己的报告**，原样存、原样给 ——
 * 形状由入口（kind）决定，这一层不认识它（见后端 job_run_log 的说明）。
 */
export type JobRun = {
  id: number
  kind: string
  started_at: string
  finished_at: string
  /** 没跑到结尾就是 null（不是 0）—— 「不知道跑了多久」和「一瞬间跑完」是两回事 */
  elapsed_ms: number | null
  finished: boolean
  /** 「跑完了」≠「干成了」：没配 key 那一轮也是 finished + ok，事在 detail 里 */
  ok: boolean
  error: string
  detail: Record<string, unknown>
}

export type RunListPage = {
  /** 库里到底有没有这张流水表 —— 「0 轮」和「表还没建起来」不是一回事 */
  has_runs: boolean
  rows: JobRun[]
  /** 这一页里有几轮没跑到结尾 / 跑着炸了（后端算好，前端不重算） */
  unfinished: number
  failed: number
}

export type RunPage = JobRun & {
  /** 有结尾才划得出时间窗。false 时 calls 空着的意思是「数不清」，不是「一次没调」 */
  window_known: boolean
  calls: CallRecord[]
  stats: CallStat[]
  total_calls: number
}

/** daily（`stacks/daily.py`）那份报告 —— 字段名就是后端 `DailyReport` 的字段名（`run_detail` 原样存的）。 */
export type DailyReport = {
  ran_at: string
  recent_days: number
  book_total: number
  /** 底册里的人：备注 → 昵称 → wxid，`display_name` 是后端算好的那个 */
  newcomers: ContactRow[]
  /** 被挡掉的 [名字, 原因]：公众号 / 系统会话 / 群 */
  skipped_contacts: [string, string][]
  probed: number
  probe_found: number
  probe_empty: number
  /** 探测失败的 [名字, 错误] —— **探测失败 != 没聊过**（下轮会自动重试） */
  probe_failed: [string, string][]
  probed_remaining: number
  recent: ContactRow[]
  refresh: DailyRefresh | null
  user_profile_version: number
  /** 细节记忆（RAG）那一步。**可选**：加这一步之前的老报告里没有这几个键，
   *  页面按"这份报告没说"处理，不补零。 */
  memory_indexed?: number
  memory_facts?: number
  memory_calls?: number
  /** 非空 = 这一轮没灌索引，原因在这里 */
  memory_skipped?: string
  llm_missing: boolean
  warnings: string[]
}

/**
 * weekly 那一轮的报告（`weekly_run_detail` + 渲卡那几项）。
 *
 * 前半段永远有；渲卡那几项只有 `--apply` 才有 —— 老 run 和 dry run 里没有，
 * 所以是 `null`/空数组，页面按"这一轮没说"处理，不当成 0。
 */
export type WeeklyReport = {
  sessions_synced: number
  messages_fetched: number
  messages_saved: number
  /** 挡掉的非真人会话数 */
  skipped: number
  /** 判定了几个人 */
  checked: number
  /** 状态真的动了几个 */
  moved: number
  applied: boolean
  /** 算不成的人：[名字, 原因]。**不是 0 就算失败** —— 下面单独摆 */
  errors: [string, string][]
  sync_error: string
  composed: number | null
  compose_unchanged: number | null
  composed_names: string[]
  user_profile_version: number | null
  user_composed: boolean
}

export type ContactRow = {
  username: string
  nick_name: string
  remark: string
  display_name: string
}

export type EpisodeResult = {
  session_id: string
  display_name: string
  is_group: boolean
  episodes_total: number
  episodes_analyzed: number
  episodes_failed: number
  episodes_remaining: number
  messages_total: number
  messages_analyzed: number
  facts_saved: number
  /** 重抽同一段对话时顶掉的旧事实。老报告里没有这个键。 */
  facts_forgotten?: number
  facts_total: number
  /** 这一轮有没有真的重写这张卡（没到日子的会沿用上一版）。 */
  profile_rendered?: boolean
  profile_version: number
  warnings: string[]
  /** 非空表示这个会话不适合做画像，直接跳过了 */
  skipped_reason: string
}

export type DailyRefresh = {
  results: EpisodeResult[]
  /** 这几个是后端补上的合计（`ProfileRefreshResult` 上的 property，asdict 带不出来） */
  contacts_refreshed: number
  episodes_analyzed: number
  episodes_failed: number
  facts_saved: number
  backlog: number
}

/**
 * 一次「我该怎么回」留给 `job_run` 的那份（后端 `reply_detail`）。
 *
 * **不是整份 advice**：`brief` 里的画像和上下文是材料，库别处都有，没进这里。
 * 在的只有这一轮的经过 + 只留条数的材料（`waiting` / `context` / 两个版本号）。
 */
/** 路由判了什么（只有走 `Dispatcher` 的那条链才存；规则 / hybrid 的 LLM 都记）。 */
export type RouteTrace = {
  /** reply / travel / unknown */
  intent: string
  /** rules = 规则判的；llm = 规则没命中后 LLM 补的 */
  source: string
  /** 人话原因（"显式回复前缀" / "命中旅游词「酒店」"…） */
  reason: string
}

/** 一条进度：某个动作刚做完，当时发给出口的短句（后台照原样摆出来）。 */
export type ProgressStep = {
  /** ack / routed / parsed / memory / tool / mcp / validated / failed */
  stage: string
  text: string
  at: string
  elapsed_ms: number
}

/** 模型自己发起的一次工具调用（这一版只有 search_memory）。 */
export type ToolCallTrace = {
  /** 第几个工具轮（1 开始） */
  round: number
  name: string
  /** 模型给的参数原样（query / k） */
  arguments: Record<string, unknown>
  /** 回来几条 */
  returned: number
  elapsed_ms: number
  /** 非空 = 这次没查成 */
  error: string
  /** 工具自己说的一句（"没配嵌入，按关键词匹配"…） */
  note: string
  /** 按来源拆的条数：rag = RAG（记忆库检索）回来的旧事；db = **挂上来的聊天原文
   *  条数**（挂在每条旧事下面，不是另一条线）。老轮次里这两个键是 `fact` / `message`
   *  （那是"旧事 + 翻库原话"两条线各几条，2026-10-23 改了）—— 页面两种都认。 */
  counts?: { rag?: number; db?: number; fact?: number; message?: number }
  /** 工具回的那几条，**每条自带 `source`** —— 后台要能看出哪条从哪来 */
  items?: ToolItem[]
}

/** 工具回的一条记录。旧事给 `statement`，聊天原话给 `text` + `who`。 */
export type ToolItem = {
  /** rag —— 老轮次里是 fact / message */
  source: string
  /** 这条旧事是库里哪一条（出事能回查）；老轮次没有 */
  fact_id?: string
  statement?: string
  text?: string
  who?: string
  said_at?: string
  /** 关键词那一路不算分，是 null */
  score?: number | null
  /** **这条旧事对应的聊天原文**（抽取时记下的出处，最多 3 条） */
  quotes?: ToolQuote[]
}

/** 一条聊天原文 —— 挂在它撑住的那条旧事下面。 */
export type ToolQuote = {
  text: string
  who: string
  said_at: string
}

/** 模型的一次调用 —— 后台「调用链」按轮次摆，工具挂在对应轮次下面。 */
export type ModelCallTrace = {
  /** 第几轮（1 开始，最终作答也算一轮） */
  round: number
  /** 这一轮是不是最后交答案的那一轮 */
  final: boolean
  /** 这一轮有没有把 search_memory 递过去 */
  tools_offered: boolean
  /** 有没有要求只回 JSON */
  json_mode: boolean
  elapsed_ms: number
  /** 这一轮要查几次记忆 */
  tool_calls: number
  /** 实现层的一句说明（比如"服务端不认 tools，退回了普通问答"） */
  note: string
}

/** 拆那一句话的经过（只有走入口 -> `Dispatcher` -> `handle_text` 的那条链才存）。 */
export type ParseTrace = {
  /** model = 模型拆的；rules = 退回死表 */
  source: string
  /** 解析模型的型号；没配 `[parser]` 就是空串 */
  model: string
  /** 模型原样吐出来的 json；没调成 / 没调就是 null */
  data: Record<string, unknown> | null
  /** 模型调用失败的原因（超时 / 截断 / 400） */
  error: string
  /** 为什么没用模型的结果（"模型说这不是回复请求"…） */
  note: string
  /** 最后拆出来的名字和重点 —— 可能是死表拆的 */
  name: string
  focus: string
  ok: boolean
}

/** 这一次带进 prompt 的记忆 —— 向量检索到的、或没配嵌入时按时间全带的。 */
export type MemoryTrace = {
  /** recall = 按这句话检索（配了嵌入）；all = 按时间全带 */
  mode: string
  /** 拿去检索的那句话（said + waiting + focus 拼出来的） */
  query: string
  /** 这个人的记忆一共多少条 */
  total: number
  /** 索引里有多少条（只有 recall 那路数得出来；跟 total 对不上 = 该重灌了） */
  indexed: number
  /** 带进 prompt 的字数 */
  chars: number
  /** 一共有多少条没带进来 */
  dropped: number
  items: {
    statement: string
    fact_id: string
    category: string
    /** 后端 dump 的本地时间串；空串 = 没记时间 */
    observed_at: string
    /** **只有向量检索有分数**；按时间全带是 null（不是 0） */
    score: number | null
  }[]
}

export type ReplyReport = {
  asked_for: string
  contact: string
  session_id: string
  is_group: boolean
  /** 库里有没有这个人 */
  known: boolean
  said: string
  /** 你点名的重点（「关于借钱」那半截）；空串 = 没说 */
  focus?: string
  /** contact / user / none —— 拿哪份画像当的底 */
  basis: string
  /** 上面那个值的人话（后端算好的，前端不重编） */
  basis_label: string
  suggestions: { text: string; why: string }[]
  /** 非空 = 模型对某个说法的否决（通常还有替代；**是有意的结果，不是失败**） */
  refusal: string
  model: string
  elapsed_ms: number
  warnings: string[]
  /** 非空 = 这条路没走通（群聊不给建议、名字撞车…） */
  blocked_reason: string
  candidates: string[]
  /** 对方在等我回几条 / 带了多条上下文 —— 只留条数，正文不进流水 */
  waiting: number
  context: number
  /** 这次从记忆里带了哪些旧事（向量检索的结果）。加这一格之前跑的轮次没有 */
  memory?: MemoryTrace | null
  /** 0 = 没有这一版画像 */
  profile_version: number
  user_profile_version: number
  /** 你发来的原话。加链路之前跑的轮次没有这一格 */
  input?: string
  /** 拆句子那一步的经过。加链路之前跑的轮次没有这一格 */
  parse?: ParseTrace
  /** 最终回给你的那段文字（手机上看到的就是它） */
  answer?: string
  /** 这一句被分到哪条链、谁判的。接路由之前跑的轮次没有这一格 */
  route?: RouteTrace
  /** 每一步当时发到出口的短句。接进度之前跑的轮次没有这一格 */
  progress?: ProgressStep[]
  /** 模型自己查记忆的经过。接工具之前跑的轮次没有这一格；空数组 = 模型没查 */
  tool_calls?: ToolCallTrace[]
  /** 模型每一轮怎么被叫的。接调用链之前跑的轮次没有这一格；空数组 = 没问模型 */
  model_calls?: ModelCallTrace[]
  /** 这一轮从哪个入口来：wecom / openclaw / cli。加双入口之前跑的轮次没有这一格 */
  channel?: string
  /** 通道自己的消息 id（幂等用；两端各一套，不混）。老轮次没有 */
  message_id?: string
  /** 通道自己的会话 id（以后旅游 session 用它当 key）。老轮次没有 */
  chat_id?: string
}

/**
 * 旅游偏好（`kind="travel"`）—— 字段名就是后端 `TravelEvidenceSet.to_detail()` /
 * `TravelBrief.to_detail()` 的字段名（原样存、原样给）。
 *
 * **两半是分开的**：`--evidence-only` 那一轮**只攒材料、不调模型**，所以没有
 * 「归纳出来的那半」；页面上得看得出是哪种，别把"没归纳"说成"归纳了没结果"。
 */

/** 一条证据：原文 + 谁说的 + 什么时候 + 从哪来。 */
export type TravelEvidence = {
  /** fact（旧事，RAG 捞的）/ message（原话，按词筛的）/ request（你发给 bot 的那句） */
  source: string
  /** contact / user / both —— 这条说的是谁 */
  who: string
  /** 后端算好的日期串；没日期就是「（没日期）」 */
  date: string
  text: string
  /** fact_id / message_id，用来回查；你手给的那句是空 */
  ref: string
  /** 只有向量那一路有分数；关键词那一路是 **null（不是 0）** */
  score: number | null
}

/** 攒到的材料。每一轮 travel 都有这一半。 */
export type TravelMaterial = {
  /** 你原话里的称呼（原样留着） */
  asked_for: string
  /** 解析到的显示名；没解析到就是你的原话 */
  contact: string
  session_id: string
  /** 库里有没有这个人 */
  known: boolean
  /** 你发给 bot 的那句话（`--me`）；空串 = 没给 */
  request: string
  /** 往前看了多少天；0 = 不限 */
  days: number
  /** 「向量」/「关键词」—— 旧事那一路这次走的哪条 */
  retrieval: string
  /** 扫了多少条聊天原话 */
  scanned: number
  facts_total: number
  /** 索引里灌了多少条。跟 facts_total 对不上 = 该重灌了 */
  facts_indexed: number
  evidence: TravelEvidence[]
  /** 非空 = 这条路没走通（名字撞车、库里没这个人） */
  blocked_reason: string
  candidates: string[]
  warnings: string[]
}

/** 一个可能的目的地。**不必是城市名**：「海边」「暖和点的地方」照原样写。 */
export type TravelDestination = {
  name: string
  /** want / avoid */
  polarity: string
  who: string
  /** known（明说过）/ inferred（**猜的**） */
  confidence: string
  /** 引用的原文/日期片段，用来核对 */
  evidence: string[]
  note: string
}

/** 一条偏好或一条约束（两者形状一样）。 */
export type TravelNote = {
  text: string
  who: string
  confidence: string
  evidence: string[]
}

/** 模型归纳出来的那半。`--evidence-only` 那一轮没有这一半。 */
export type TravelBriefPart = {
  destinations: TravelDestination[]
  preferences: TravelNote[]
  constraints: TravelNote[]
  /** 没依据、这次说不出来的 —— 空着比写错强，但空着不说会让人以为查全了 */
  unknown: string[]
  /** true = 模型没读成（超时 / 返回不合法）—— 不是「材料里没依据」 */
  failed: boolean
  model: string
  elapsed_ms: number
  warnings: string[]
}

/** 行程里的一个点（后端 `plan.days[].stops[]`）。 */
export type TravelStop = {
  name: string
  kind: string
  arrive: string
  visit_minutes: number
  travel_minutes: number
  travel_mode: string
  open_time: string
  price: string
  note: string
}

export type TravelDay = {
  day: number
  date: string
  area: string
  stay: string
  note: string
  busy_minutes: number
  stops: TravelStop[]
}

/** 模型排出来的行程（后端 `plan`）。`failed` = 这一版没排成。 */
export type TravelPlanPart = {
  origin: string
  destination: string
  budget: string
  assumptions: string[]
  unknown: string[]
  failed: boolean
  days: TravelDay[]
  stop_count: number
}

/** 校验器挑出来的一条。`high` 会触发修复；`low` 只是提示。 */
export type TravelIssue = {
  code: string
  severity: string
  day: number
  message: string
  hint: string
}

/** 确定性校验的结果（后端 `validation` / 修复后那份在 `repaired`）。 */
export type TravelValidation = {
  ok: boolean
  checks: Record<string, number>
  issues: TravelIssue[]
}

/** 这一轮地图真回过什么（后端 `map`）。 */
export type TravelMapPart = {
  calls: Record<string, number>
  errors: string[]
  routes: number
  pois: number
}

/** 一次行程的短期记忆（后端 `detail.trip`）—— 这一句是不是接着上一趟说的。 */
export type TravelTripPart = {
  /** 已定的槽位（「目的地杭州、2 天、寒假」）；空串 = 这一趟还没定下什么 */
  slots: string
  /** 已经记了几轮原话（只留最近 6 轮，更早的滑出去了） */
  turns: number
  /** 这一句另起了一趟（换了目的地 / 说了重新规划）—— 上一版作废 */
  restarted: boolean
  /** 上一版行程存下来了（下一轮在它上面改，不从头排） */
  has_plan: boolean
  /** 用户说「算了 / 不去了」：这一趟清掉了 */
  cancelled: boolean
}

export type TravelReport = {
  material: TravelMaterial
  /** null = 这一轮只攒了材料（`--evidence-only`），没让模型看过 */
  brief: TravelBriefPart | null
  /** 只有"排行程"那种 run 才有这一段（`travel_cli plan` / 微信里说一句话） */
  plan?: TravelPlanPart
  validation?: TravelValidation
  /** 修复那一轮改完再校验的结果（改之前那份在 `validation` 里） */
  repaired?: TravelValidation
  repair_kept?: boolean
  map?: TravelMapPart
  map_provider?: string
  /** 这一趟的短期记忆（没有就是没记 —— 老 run 和 `--evidence-only` 都没有） */
  trip?: TravelTripPart
  /** 关于这一趟的提醒（滑出窗口的轮次、上一趟作废这类） */
  trip_warnings: string[]
}

/** 主 Agent 一轮里调子 Agent 的一次记录（后端 `detail.tool_calls[]`）。 */
export type AgentToolCall = {
  name: string
  arguments: Record<string, unknown>
  digest: string
  error: string
  refused: string
  elapsed_ms: number
}

/** 主 Agent 那一轮的详情（`job_run.kind = "agent"`）。 */
export type AgentReport = {
  input: string
  answer: string
  /** 非空 = 这一轮停下来问用户（不是失败）；下一轮回答完才继续 */
  question: string
  options: string[]
  /** 有值 = 这一轮是"接着上次的问题"，里面是上一轮的问与答 */
  answered?: { question: string; original: string; asks: number }
  /** 这一轮进来时这个会话有进行中的行程（`detail.trip_note`）—— 只是线索 */
  trip_note?: string
  delegated: string[]
  failed: boolean
  reason: string
  model: string
  elapsed_ms: number
  rounds: number
  warnings: string[]
  tool_calls: AgentToolCall[]
}

/** 评测里的一条样本（后端 `_sample_detail`）。 */
export type EvalSampleReport = {
  when: string
  /** 对方连着说的（要回的那句） */
  stimulus: string
  /** 我真实回的 —— 藏在库里，页面并排摆出来才知道够不够像 */
  actual: string
  candidates: string[]
  refusal: string
  /** **可能是 null**：没评上分（裁判答歪 / 调用失败），不是 0 分 */
  score: number | null
  /** hit / partial / miss；空串 = 没评上（阈值在 Python 那边，这里只认这个串） */
  verdict: string
  scored: boolean
  /** 裁判认为最接近真实回复的那条 */
  best: string
  why: string
  error: string
  /** 对方那几句压根看不到内容（语音/图片）—— 分数得分开看 */
  blind: boolean
  elapsed_ms: number
}

/** 一轮评测留给 `job_run` 的那份（后端 `eval_detail`）。 */
export type EvalReport = {
  contact: string
  session_id: string
  advisor_model: string
  judge_model: string
  /** 只抽了题、没跑模型：样本里没有候选 */
  dry_run: boolean
  elapsed_ms: number
  /** 评测自己花掉的（写候选 / 裁判各一行），可能空 */
  usage: string
  blocked_reason: string
  /** 抽不出来的样本（太短、占位符、对方说了我没回…），已经是人话 */
  skipped: string[]
  samples: EvalSampleReport[]
  /** 下面这几个数是后端补的（property，asdict 带不出来） */
  scored: number
  hits: number
  hit_rate: number
  mean_score: number
  /** 只说明原因的 / 题面是空的 / 有候选但没评上分 / 压根没跑出候选 */
  refused: number
  blind: number
  unscored: number
  failed: number
}

/**
 * 我的默认画像（`/api/me`，源头是 `profile_cli refresh-user` 那一版）。
 *
 * 跟联系人画像一样分两层：**风格基线**（`style`，全是代码统计出来的）和
 * **关系化差异**（`tones`，我对着不同类关系说话不一样）。
 */
export type MeStyle = {
  /** 统计了多少条「我发的」消息 */
  messages: number
  contacts_covered: number
  avg_length: number
  /** ≤3 字的比例 */
  short_reply_ratio: number
  emoji_rate: number
  question_rate: number
  /** 多的在前 —— 后端排好的，这里不再排 */
  particles: { text: string; count: number }[]
  phrases: { text: string; count: number }[]
}

export type MeTrait = {
  statement: string
  support: number
  confidence: string
  confidence_label: string
}

export type MeTone = {
  relation_type: string
  description: string
  /** **可能是 null**：这类关系下没几条我说的消息，算不出句长 —— 别读成 0 字 */
  avg_length: number | null
  sample_contacts: string[]
}

export type MeProfile = {
  version: number
  updated_at: string
  /** high / medium / low —— 标签另有一份（跟实体上的 property 一一对应） */
  confidence: string
  confidence_label: string
  contacts_analyzed: number
  facts_used: number
  style: MeStyle
  traits: MeTrait[]
  boundaries: string[]
  tones: MeTone[]
}

/** 我对某个联系人的看法 —— 就是那张关系卡上的 `attitude` 一段。 */
export type MeAttitude = {
  session_id: string
  display_name: string
  is_group: boolean
  relationship: string
  closeness: string
  my_stance: string
  my_typical_reply: string
  boundaries: string[]
  open_loops: string[]
  updated_at: string
}

/** `/api/me`：没跑过 refresh-user 就是 `has_profile: false`（这不是错误）。 */
export type MeResponse = {
  has_profile: boolean
  profile: MeProfile | null
  /** 每个联系人一张（只取有态度那段的卡）；跟我的画像是不是空着无关 */
  attitudes: MeAttitude[]
}

