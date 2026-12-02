// 链路里那两个共用步骤：**路由**和**拆句**。
//
// 为什么要抽出来（2026-10-22）：这两步的数据**任何 kind 都有**（`detail.route` /
// `detail.parse`），但以前只有回复链摆得出它们（摆在链路里）。别的 kind（闲聊 /
// 搜记忆 / 旅游）没有链路可摆，就得再写一遍渲染 —— 那是同一件事两份实现，
// 改一处另一处不会跟着变（`views/layout.py` 开头骂的就是这种事）。
//
// 所以：**渲染只有这一份**。回复链把它摆进链路（② ③），run 页把同样的两步摆在
// 自己那张卡里。

import type { ParseTrace, RouteTrace, ToolItem } from '../types'
import { Dot } from './bits'

export function Step({
  kind,
  state,
  title,
  lines = [],
}: {
  kind: string
  state: string
  title: string
  lines?: string[]
}) {
  return (
    <div className="step">
      <Dot state={state} />
      <div className="stepBody">
        <div className="stepTop">
          <span className="stepKind">{kind}</span>
          <span>{title}</span>
        </div>
        {lines.map((line, index) => (
          <div className="stepDetail" key={`${index}-${line}`}>
            {line}
          </div>
        ))}
      </div>
    </div>
  )
}

export function parseStep(parse?: ParseTrace): { state: string; title: string; lines: string[] } {
  if (!parse) {
    return {
      state: 'idle',
      title: '这一轮没留下拆句经过（加链路之前跑的）',
      lines: [],
    }
  }

  const lines: string[] = []
  if (parse.model) lines.push(`模型：${parse.model}`)
  if (parse.data) lines.push(`模型原样说：${JSON.stringify(parse.data)}`)
  if (parse.error) lines.push(`调用失败：${parse.error}`)
  if (parse.note) lines.push(`说明：${parse.note}`)

  const result = `最后拆出：名字「${parse.name || '（空）'}」` +
    `，重点「${parse.focus || '（空）'}」`
  lines.push(result)

  if (parse.source === 'model') {
    // 规则先走：能拆的句子根本不会到这里，模型只补规则拆不出的
    return { state: 'done', title: '模型补拆的（规则没拆出名字）', lines }
  }
  return {
    state: parse.ok ? 'done' : 'warning',
    title: parse.ok ? '死规则拆的（没花解析调用）' : '规则也没拆出来',
    lines,
  }
}

const INTENT_LABELS: Record<string, string> = {
  reply: '回复',
  travel: '旅游',
  memory: '查记录',
  unknown: '没听出来',
}

export function routeStep(route?: RouteTrace): { state: string; title: string; lines: string[] } {
  if (!route) {
    return {
      state: 'idle',
      title: '这一轮没留下路由经过（接路由之前跑的）',
      lines: [],
    }
  }
  const intent = INTENT_LABELS[route.intent] || route.intent
  const how = route.source === 'llm' ? '入口那一档判的' : '规则判的'
  return {
    state: route.intent === 'reply' ? 'done' : route.intent === 'unknown' ? 'warning' : 'info',
    title: `路由：${intent}（${how}）`,
    lines: route.reason ? [`为什么：${route.reason}`] : [],
  }
}

// 一条记录的来源：`rag` = 从 RAG（记忆库/事实向量库）回来的，`db` = 从聊天库翻出来的
// 原话。**老轮次里这两个值是 `fact` / `message`**（2026-10-23 改的名，见
// `reply_memory_tool.py` 里那两行注释）—— 老流水照样得认，所以两种都留着。
// 一条记录的来源：`rag` = 从 RAG（记忆库/事实向量库）回来的；`db` / `message` 是
// **老轮次**里"翻聊天库搜出来的原话"（2026-10-23 那条线删了，改成挂 `quotes`）。
const SOURCE_LABELS: Record<string, string> = {
  rag: 'RAG',
  db: '原话',
  fact: 'RAG',
  message: '原话',
}

/** 一条记录的来源：`rag` = 从 RAG（事实向量库）回来的，`db` = 从聊天库翻出来的。 */
function sourceLabel(source: string | undefined): string {
  return SOURCE_LABELS[source ?? ''] ?? (source || '?')
}

/**
 * 一次工具调用摆成几行：**第一行是汇总，下面每条旧事一行、旧事下面挂它自己的原文**。
 *
 * 只写"回来 N 条"是不够的：**这条结论抽得对不对**要看它对应的聊天原文（`quotes`）——
 * 结论可能抽歪，原文是当时真说的。
 *
 * 三种形状都吃：
 * - 现在：`counts {rag, db}`，`db` 数的是**挂上来的原文条数**（不是另一条线的条数）；
 * - 2026-10-23 之前：`counts {fact, message}`，那是"旧事 + 翻库原话"两条线各几条；
 * - 回复链那份 `returned` 是条数（number），闲聊 / 搜记忆的是原文（string）。
 */
export type ToolLineInput = {
  round: number
  name: string
  arguments: Record<string, unknown>
  returned?: number | string
  elapsed_ms: number
  error: string
  note?: string
  /** `rag`/`db` 是现在的键，`fact`/`message` 是老轮次的（两种都认） */
  counts?: { rag?: number; db?: number; fact?: number; message?: number }
  items?: ToolItem[]
}

export function toolLines(call: ToolLineInput): string[] {
  const query = typeof call.arguments?.query === 'string' ? call.arguments.query : ''
  const asked = query ? `查「${query}」` : '查了一次'
  const items = call.items ?? []
  // 老轮次（`fact` / `message` 那两个键）跟现在的口径不一样，分开算
  const legacy = call.counts?.fact !== undefined || call.counts?.message !== undefined
  const facts = call.counts
    ? (legacy ? call.counts.fact ?? 0 : call.counts.rag ?? 0)
    : items.length
  const quotes = legacy ? call.counts?.message ?? 0 : call.counts?.db ?? 0
  const total = typeof call.returned === 'number' ? call.returned : facts + (legacy ? quotes : 0)
  const split = call.counts
    ? (legacy
        ? `（旧事 ${facts} · 原话 ${quotes}）`
        : `（旧事 ${facts}${quotes ? ` · 其中 ${quotes} 条带原文` : ''}）`)
    : ''
  const result = call.error ? `没查成：${call.error}` : `回来 ${total} 条${split}`
  const note = call.note ? `；${call.note}` : ''
  const lines: string[] = [`　→ ${call.name} ${asked} → ${result} · ${call.elapsed_ms}ms${note}`]
  for (const item of items) {
    const text = item.statement || item.text || ''
    if (!text) continue
    const who = item.who ? ` · ${item.who}` : ''
    const when = item.said_at ? `（${item.said_at.slice(0, 10)}${who}）` : ''
    lines.push(`　　　[${sourceLabel(item.source)}] ${text}${when}`)
    // 旧事下面挂着它**自己的聊天原文**（抽取时记下的出处）—— 缩一层摆出来
    for (const quote of item.quotes ?? []) {
      if (!quote.text) continue
      const quoteWho = quote.who ? ` · ${quote.who}` : ''
      const quoteWhen = quote.said_at ? `（${quote.said_at.slice(0, 10)}${quoteWho}）` : ''
      lines.push(`　　　　　[原文] ${quote.text}${quoteWhen}`)
    }
  }
  return lines
}
