// 一次调用一行，点开看那次的原文。
//
// 展开体是**原文**，这是这个页面存在的理由：模型那一刻看到的和写出来的，
// 是判断"这次为什么花这么多/为什么答成这样"的唯一依据。所以不折叠、不摘要、
// 不换行省略，原文多长就显示多长 —— 后端现在全文都留（PAYLOAD_LIMIT = 0），
// 以前截在 4000 字，正好把最近的对话和「要回的那句话」截没。
//
// **但"原文"不等于"把 json.dumps 的字符串直接贴出来"**（2026-11-12 改）：
// 工具那条链的 prompt 是 `{"messages": [...]}` 一整串 JSON，里面的换行是 `\n`
// 两个字符，人眼看到的是一行糊到底。所以这里先试着解析：
//   - 认得出 `messages` / `input` / `instructions` → 按消息一块一块摆出来，
//     正文用 `pre-wrap`（真的换行）；
//   - 认不出 → 原样贴（老的两段式 `[system]…[user]…` 本来就是人话）；
//   - 永远留一个「原始 JSON」折叠块，要核对字节就看它。

import { useState } from 'react'

import { fmtTokens, stamp } from '../format'
import type { CallRecord } from '../types'
import { Dot } from './bits'

type Dict = Record<string, unknown>

function parseObject(text: string): Dict | null {
  const trimmed = text.trim()
  if (!trimmed.startsWith('{')) return null
  try {
    const data = JSON.parse(trimmed)
    return data && typeof data === 'object' && !Array.isArray(data) ? (data as Dict) : null
  } catch {
    return null
  }
}

/** 把任意一份值变成能读的文字：字符串原样，别的按 JSON 缩进。 */
function textOf(value: unknown): string {
  if (typeof value === 'string') return value
  if (value === null || value === undefined) return ''
  return JSON.stringify(value, null, 2)
}

/** Responses 的 `content` 可能是 `[{type: "output_text", text: "…"}]`。 */
function contentOf(value: unknown): string {
  if (Array.isArray(value)) {
    return value
      .map((part) => {
        if (part && typeof part === 'object' && 'text' in part) {
          return String((part as Dict).text ?? '')
        }
        return textOf(part)
      })
      .join('')
  }
  return textOf(value)
}

function Block({ role, text }: { role: string; text: string }) {
  if (!text.trim()) return null
  return (
    <div className="payloadMessage">
      <div className="payloadRole">{role}</div>
      <pre>{text}</pre>
    </div>
  )
}

function InputItem({ item }: { item: Dict }) {
  const kind = String(item.type || item.role || '')
  if (kind === 'function_call') {
    return <Block role={`调用 ${String(item.name || '')}`} text={textOf(item.arguments)} />
  }
  if (kind === 'function_call_output') {
    return <Block role={`结果 ${String(item.call_id || '')}`} text={textOf(item.output)} />
  }
  return <Block role={kind || 'item'} text={contentOf(item.content)} />
}

function ChatMessage({ message }: { message: Dict }) {
  const role = String(message.role || '')
  const calls = Array.isArray(message.tool_calls) ? (message.tool_calls as Dict[]) : []
  const callText = calls
    .map((call) => {
      const fn = (call.function as Dict | undefined) ?? {}
      return `${String(fn.name || '')} ${textOf(fn.arguments)}`
    })
    .join('\n')
  return (
    <>
      <Block role={role} text={contentOf(message.content)} />
      {callText ? <Block role={`${role} · 工具调用`} text={callText} /> : null}
    </>
  )
}

/** 一份认得出的请求体：元信息 + 一条条消息 + 原始 JSON 折叠块。 */
export function Structured({ data, raw }: { data: Dict; raw: string }) {
  const messages = Array.isArray(data.messages) ? (data.messages as Dict[]) : []
  const input = Array.isArray(data.input) ? (data.input as Dict[]) : []
  const inputText = typeof data.input === 'string' ? data.input : ''
  const instructions = typeof data.instructions === 'string' ? data.instructions : ''
  const tools = Array.isArray(data.tools) ? (data.tools as Dict[]) : []
  const toolNames = tools
    .map((tool) => {
      const fn = (tool.function as Dict | undefined) ?? tool
      return String(fn.name || '')
    })
    .filter(Boolean)
  const meta = [
    data.model ? `模型 ${String(data.model)}` : '',
    data.temperature !== undefined ? `temperature ${String(data.temperature)}` : '',
    data.max_tokens !== undefined ? `max_tokens ${String(data.max_tokens)}` : '',
    data.max_output_tokens !== undefined
      ? `max_output_tokens ${String(data.max_output_tokens)}`
      : '',
    toolNames.length ? `工具 ${toolNames.join('、')}` : '',
  ].filter(Boolean)

  return (
    <div className="payloadParsed">
      {meta.length ? <div className="payloadMeta">{meta.join('　｜　')}</div> : null}
      {instructions ? <Block role="system（instructions）" text={instructions} /> : null}
      {messages.map((message, index) => (
        <ChatMessage key={`m${index}`} message={message} />
      ))}
      {inputText ? <Block role="user（input）" text={inputText} /> : null}
      {input.map((item, index) => (
        <InputItem key={`i${index}`} item={item} />
      ))}
      <details className="payloadRaw">
        <summary>原始 JSON（{raw.length} 字）</summary>
        <pre>{raw}</pre>
      </details>
    </div>
  )
}

function Payload({
  label,
  text,
  fallback,
  structured = false,
}: {
  label: string
  text: string
  fallback: string
  structured?: boolean
}) {
  const data = structured ? parseObject(text) : null
  return (
    <div className="payloadSection">
      <h4 className="payloadLabel">
        {label}（{text.length} 字）
      </h4>
      {data ? <Structured data={data} raw={text} /> : <pre>{text || fallback}</pre>}
    </div>
  )
}

export function CallRow({
  call,
  showContact = true,
}: {
  call: CallRecord
  showContact?: boolean
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        className="logRow"
        data-failed={!call.ok}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="leading">
          <svg
            className="arrow"
            data-open={open}
            width="10"
            height="10"
            viewBox="0 0 10 10"
            aria-hidden="true"
          >
            <path d="M2.5 1.5 L7.5 5 L2.5 8.5 Z" fill="currentColor" />
          </svg>
        </span>
        <span className="logTime">{stamp(call.at)}</span>
        <Dot state={call.ok ? 'done' : 'error'} />
        <span className="logPurpose">{call.purpose || 'llm'}</span>
        <span className="logWho">{showContact ? `归 ${call.contact || '公共'}` : call.model}</span>
        {/* 失败的那次，把错误顶到最显眼的地方，不用点开就能看见 */}
        <span className="logSummary">{call.error || `${call.model} ｜ 点开看 prompt / 响应`}</span>
        <span className="logNum">{fmtTokens(call.total_tokens)} tok</span>
        <span className="logNum miss">未命中 {fmtTokens(call.cache_miss_tokens)}</span>
        <span className="logNum">{call.elapsed_ms} ms</span>
      </button>
      {open ? (
        <div className="payload">
          <Payload label="PROMPT" text={call.prompt} fallback="（这次没留原文）" structured />
          <div className="payloadDivider" />
          <Payload label="RESPONSE" text={call.response} fallback="（空）" />
        </div>
      ) : null}
    </>
  )
}

export function CallList({ calls, showContact = true }: { calls: CallRecord[]; showContact?: boolean }) {
  if (calls.length === 0) {
    return (
      <div className="empty">
        没有符合条件的调用 —— 跑一轮任务（daily / reply_cli）就会有。
      </div>
    )
  }
  return (
    <>
      {calls.map((call, index) => (
        // 同一秒可能有好几条（重试、并发），光用时间当 key 会撞
        <CallRow key={`${call.at}-${call.purpose}-${index}`} call={call} showContact={showContact} />
      ))}
    </>
  )
}
