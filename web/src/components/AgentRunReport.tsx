// 主 Agent 那一轮（`job_run.kind = "agent"`）。
//
// 摆法：**先看你收到的那段话**（`answer`），再看它"找谁干了什么"—— 因为读的人第一件事是
// 确认"我到底收到了什么"，第二件事才是"这话哪来的"。每个子 Agent 下面摆的是
// **主 Agent 当时看到的那份结论**（`digest`）—— 用它核对"主 Agent 有没有照抄、
// 有没有改写数字"（prompt 里明确要求它照原样摆，改了就是问题）。
//
// 子 Agent 自己那一轮（偏好材料 / 地图查了几次 / 校验）不在这儿：它们各自有
// `kind=travel|memory|reply` 的 run 行，按 `parent_run_id` 能对上。

import type { AgentReport, AgentToolCall } from '../types'
import { Card, Dot, Tag } from './bits'

const TOOL: Record<string, string> = {
  travel_agent: '旅游子 Agent',
  memory_agent: '查记忆子 Agent',
  reply_agent: '写回复子 Agent',
}

function toolLabel(name: string): string {
  return TOOL[name] ?? name
}

function callState(call: AgentToolCall): 'done' | 'warning' | 'info' {
  if (call.error) return 'warning'
  if (call.refused) return 'info'
  return 'done'
}

function callNote(call: AgentToolCall): string {
  if (call.error) return '没做成'
  if (call.refused) return call.refused
  return `${call.elapsed_ms} ms`
}

export function AgentRunReport({ report }: { report: AgentReport }) {
  const dispatched = report.tool_calls.filter((call) => !call.refused)
  return (
    <>
      <Card
        title="主 Agent 这一轮"
        note={`${report.model || '（没记模型）'} · ${report.rounds} 轮 · ${report.elapsed_ms} ms`}
      >
        <div className="kv">
          <span className="k">你发的</span>
          <span>{report.input || '（没记下来）'}</span>
          {report.trip_note ? (
            <>
              <span className="k">进行中的行程</span>
              <span>{report.trip_note}</span>
            </>
          ) : null}
          {report.answered ? (
            <>
              <span className="k">接着上次的</span>
              <span>
                问过「{report.answered.question}」· 答的是「{report.input}」
                <span className="dim">（第 {report.answered.asks} 次问答）</span>
              </span>
            </>
          ) : null}
          <span className="k">派了谁</span>
          <span>
            {report.delegated.length > 0
              ? report.delegated.map(toolLabel).join(' → ')
              : '自己答的（没派给子 Agent）'}
          </span>
        </div>
        {report.failed ? (
          <div className="line warn">
            <Tag tone="danger">没答成</Tag>
            <span>{report.reason || '主助手这一轮没给出来'}</span>
          </div>
        ) : null}
        {report.warnings.map((warning) => (
          <div className="line warn" key={warning}>
            <Tag tone="warning">注意</Tag>
            <span>{warning}</span>
          </div>
        ))}
      </Card>

      {report.question ? (
        <Card title="它停下来问你" note="拿不准 —— 你答一句就接着干（说「算了」就放下）">
          <div className="entry">
            <Dot state="warning" />
            <span className="entryText">
              {report.question}
              {report.options.length > 0 ? (
                <div className="dim">
                  {report.options.map((option, index) => (
                    <div key={`${index}-${option}`}>
                      {index + 1}) {option}
                    </div>
                  ))}
                </div>
              ) : null}
              <div className="dim">
                下一句会被当成这个问题的回答；要放下就说「算了」。
              </div>
            </span>
          </div>
        </Card>
      ) : null}

      <Card title="你收到的" note="主 Agent 写的那段话（是要原样发给你的）">
        <div className="entry">
          <Dot state={report.failed ? 'warning' : 'done'} />
          <span className="entryText">{report.answer || '（这一轮没有答出来的话）'}</span>
        </div>
      </Card>

      {dispatched.length > 0 ? (
        <Card
          title="它找谁干了什么"
          note={`${dispatched.length} 次 · 下面是它当时看到的结论（核对有没有改写）`}
        >
          {dispatched.map((call, index) => (
            <div className="entry" key={`${call.name}-${index}`}>
              <Dot state={callState(call)} />
              <span className="entryText">
                {toolLabel(call.name)}
                <span className="dim">　{callNote(call)}</span>
                <div className="dim mono">
                  {Object.entries(call.arguments)
                    .map(([key, value]) => `${key}=${String(value)}`)
                    .join('　')}
                </div>
                {call.error ? (
                  <div className="dim">没做成：{call.error}</div>
                ) : (
                  <pre className="mono dim">{call.digest}</pre>
                )}
              </span>
            </div>
          ))}
        </Card>
      ) : null}
    </>
  )
}
