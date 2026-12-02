// 一次「我该怎么回」的整条链路：你发来的话 → 拆句 → 认人 → 备料 → 问模型 → 回给你的那段。
//
// 这一版的目的只有一个：**断了的时候看得出来断在哪一步**。以前的报告只写"问了谁、
// 给了什么"，拆句子和"为什么没问模型"看不见 —— 于是页面上只剩一句"这条路走不通"。
//
// 老轮次（加链路之前跑的）没有 `input` / `parse` / `answer` 这三格：照实说没存，
// 不拿别的字段补成"像是存过"。

import { fmtDuration } from '../format'
import type { ModelCallTrace, ReplyReport } from '../types'
import { Card, Dot, Tag } from './bits'
import { Step, parseStep, routeStep, toolLines } from './steps'

const STAGE_LABELS: Record<string, string> = {
  ack: '收到',
  routed: '路由',
  parsed: '拆句',
  memory: '记忆',
  tool: '工具',
  mcp: 'MCP',
  validated: '校验',
  failed: '失败',
}

function stageLabel(stage: string): string {
  return STAGE_LABELS[stage] || stage
}

function modelLine(call: ModelCallTrace, suggestions: number): string {
  const parts = [
    `第 ${call.round} 轮`,
    call.final ? '最终作答' : '带工具',
    `${call.elapsed_ms}ms`,
  ]
  if (call.tools_offered) {
    parts.push(call.tool_calls > 0 ? `要查 ${call.tool_calls} 次记忆` : '没要工具')
  }
  if (call.json_mode) parts.push('只回 JSON')
  if (call.final) parts.push(`给了 ${suggestions} 条候选`)
  if (call.note) parts.push(call.note)
  return parts.join(' · ')
}


// 模型轮次和工具调用按发生顺序摆在一起 —— 只把工具摆一格、模型摆一格，
// 看不出"谁先谁后、查完以后又问了什么"。
function callChainStep(report: ReplyReport): {
  state: string
  title: string
  lines: string[]
} {
  const calls = report.model_calls
  const tools = report.tool_calls ?? []
  const modelCalled = Boolean(report.model)

  if (!calls) {
    // 接调用链之前跑的轮次：如果还留着工具调用，就至少把那一半摆出来
    if (tools.length > 0) {
      return {
        state: tools.some((call) => call.error) ? 'warning' : 'done',
        title: '这一轮只留下工具调用（模型轮次是后来才记的）',
        lines: tools.flatMap(toolLines),
      }
    }
    return {
      state: 'idle',
      title: '这一轮没留下调用链（接调用链之前跑的）',
      lines: [],
    }
  }

  if (!modelCalled || calls.length === 0) {
    // 名字撞车也是"没往下走"的一种（blocked_reason 是空串，候选在 candidates 里），
    // 不能写成"没有要回的话"（2026-11-02 修）
    const collision = report.candidates.length > 0
    return {
      state: report.blocked_reason || collision ? 'warning' : 'idle',
      title: '没有问写回复的模型',
      lines: [
        report.blocked_reason
          ? '在备料那一步就停了，没花这次调用。'
          : collision
            ? '名字同时匹配到几个会话，一个都没敢猜 —— 没花这次调用。'
            : '没有要回的话，没花这次调用。',
      ],
    }
  }

  const lines: string[] = []
  for (const call of calls) {
    lines.push(modelLine(call, report.suggestions.length))
    for (const tool of tools.filter((item) => item.round === call.round)) {
      lines.push(...toolLines(tool))
    }
  }
  lines.push('prompt / 响应原文在下面「这一轮的调用」里。')
  return {
    state: tools.some((call) => call.error) ? 'warning' : 'done',
    title: `${report.model} · ${fmtDuration(report.elapsed_ms)} · ${calls.length} 次模型调用`,
    lines,
  }
}

function channelLabel(channel: string): string {
  if (channel === 'wecom') return '企业微信'
  if (channel === 'openclaw') return 'OpenClaw 微信'
  return channel
}

export function ReplyChain({ report }: { report: ReplyReport }) {
  const parse = parseStep(report.parse)
  const route = routeStep(report.route)
  const chain = callChainStep(report)
  const progress = report.progress ?? []
  const waited = report.waiting
  const entry = report.channel ? channelLabel(report.channel) : ''

  return (
    <Card title="链路" note="从你发的那句话到手机上看到的那段文字，按顺序">
      <div className="chain">
        <Step
          kind="① 输入"
          state="done"
          title={report.input || '（这一轮没存下你发来的原话）'}
          lines={[
            ...(entry ? [`入口：${entry}`] : []),
            ...(report.message_id ? [`message id：${report.message_id}`] : []),
          ]}
        />

        <Step kind="② 路由" state={route.state} title={route.title} lines={route.lines} />

        <Step kind="③ 拆句" state={parse.state} title={parse.title} lines={parse.lines} />

        <Step
          kind="④ 认人"
          state={report.known ? 'done' : 'warning'}
          title={`${report.contact}${report.is_group ? '（群）' : ''}` +
            (report.asked_for && report.asked_for !== report.contact
              ? `　（你打的是「${report.asked_for}」）`
              : '')}
          lines={[
            report.known
              ? `库里认识这个人：${report.session_id || '（没有会话 id）'}`
              : '库里没有这个人 —— 只能用你给的那句话',
            ...(report.candidates.length > 0
              ? [`撞名了，一个都没敢猜：${report.candidates.join(' / ')}`]
              : []),
          ]}
        />

        <Step
          kind="⑤ 备料"
          state={report.blocked_reason ? 'warning' : 'done'}
          title={report.said ? `要回的那句：${report.said}` : '没有要回的那句'}
          lines={[
            `对方在等我回 ${waited} 条；带了 ${report.context} 条上下文；` +
              `他的画像 v${report.profile_version}${report.profile_version === 0 ? '（没有）' : ''}、` +
              `我的 v${report.user_profile_version}；依据：${report.basis_label}`,
            ...(report.memory
              ? [
                  `记忆：${report.memory.mode === 'recall' ? '按这句话检索' : '按时间全带'}，` +
                    `带了 ${report.memory.items.length} 条（一共 ${report.memory.total} 条）`,
                ]
              : []),
            ...(report.focus ? [`你点名的重点：${report.focus}`] : []),
            ...report.warnings.map((warning) => `注意：${warning}`),
            ...(report.blocked_reason ? [`停在这里：${report.blocked_reason}`] : []),
          ]}
        />

        <Step kind="⑥ 调用链" state={chain.state} title={chain.title} lines={chain.lines} />

        <Step
          kind="⑦ 回给你的"
          state={report.answer ? 'done' : 'idle'}
          title={report.answer || '（这一轮没存下最终文字）'}
          lines={report.answer ? ['手机上看到的就是这一段。'] : []}
        />
      </div>

      {/* 进度是「当时发到出口的短句」：跟上面的链路步骤不是一一对应 ——
          中间几条可能因为间隔太近被压掉发送，但后台这里一条不少。 */}
      {progress.length > 0 ? (
        <div className="step">
          <Dot state="info" />
          <div className="stepBody">
            <div className="stepTop">
              <span className="stepKind">进度</span>
              <span>每完成一步，当时发给出口的短句</span>
            </div>
            {progress.map((event, index) => (
              <div className="stepDetail" key={`${event.stage}-${index}-${event.at}`}>
                {event.elapsed_ms}ms · {stageLabel(event.stage)}：{event.text}
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {/* 有说明是有意的结果，不是失败 —— 单独标出来，别让人以为是没跑成 */}
      {report.refusal ? (
        <div className="line warn">
          <Tag tone="info">说明</Tag>
          <span>模型对这个说法的意见：{report.refusal}</span>
        </div>
      ) : null}
    </Card>
  )
}
