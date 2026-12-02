// 某一轮任务：它干了什么（报告）、花了什么（这轮的调用）。
//
// 调用不是"归到人头"的那种账 —— 调用流水里没有 run_id，靠的是 `[开始, 结尾]`
// 这个时间窗把它们框住（见后端 `run_page`）。所以**没跑到结尾的那一轮没有调用可看**：
// 没有"结尾"那一刻，这个窗口就是敞的，列出来只会把后面几轮算进来。

import type { ReactNode } from 'react'

import { fetchRun } from '../api'
import { Card, Dot, ErrorBox, Loading, Pill, Tag } from '../components/bits'
import { CallList } from '../components/CallRow'
import { EvalRunReport } from '../components/EvalRunReport'
import { ReplyChain } from '../components/ReplyChain'
import { ReplyRunReport } from '../components/ReplyRunReport'
import { RunReport } from '../components/RunReport'
import { Shell } from '../components/Shell'
import { Step, parseStep, routeStep, toolLines } from '../components/steps'
import { AgentRunReport } from '../components/AgentRunReport'
import { TravelRunReport } from '../components/TravelRunReport'
import { WeeklyRunReport } from '../components/WeeklyRunReport'
import { StatList } from '../components/entries'
import { fmtDuration, stamp } from '../format'
import {
  runToolCalls,
  agentReport,
  dailyReport,
  entryBlockedReason,
  entryParse,
  entryRoute,
  evalReport,
  replyReport,
  runState,
  runStateText,
  travelCancelled,
  travelReport,
  weeklyReport,
} from '../runs'
import type { ContactBrief } from '../types'
import { useAsync } from '../useAsync'

export function RunPageView({
  runId,
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  runId: number
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  const { data, error, loading, reload } = useAsync(() => fetchRun(runId), [runId])

  const shell = (title: string, body: ReactNode, right?: ReactNode) => (
    <Shell
      title={title}
      active="runs"
      crumbs={['任务流水']}
      right={right}
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
    >
      {body}
    </Shell>
  )

  if (loading) return shell(`任务 #${runId}`, <Loading />)
  if (error || !data) {
    return shell(
      `任务 #${runId}`,
      <Card title="读不出来">
        <ErrorBox message={error || '没有数据'} onRetry={reload} />
      </Card>,
    )
  }

  const run = data
  const report = dailyReport(run)
  const agent = agentReport(run)
  const reply = replyReport(run)
  const evaluation = evalReport(run)
  const travel = travelReport(run)
  const weekly = weeklyReport(run)
  const entryParseTrace = entryParse(run)
  const toolCalls = runToolCalls(run)
  const entryRouteTrace = entryRoute(run)

  return shell(
    `任务 #${run.id}`,
    <>
      <Card title="这一轮" note={`入口 ${run.kind}`}>
        <div className="kv">
          <span className="k">开始</span>
          <span className="mono">{stamp(run.started_at)}</span>
          <span className="k">结尾</span>
          <span className="mono">
            {run.finished_at ? stamp(run.finished_at) : '没有 —— 没跑到结尾'}
          </span>
          <span className="k">耗时</span>
          <span className="mono">{fmtDuration(run.elapsed_ms)}</span>
          <span className="k">状态</span>
          <span>
            <Dot state={runState(run)} /> {runStateText(run)}
          </span>
        </div>
        {run.error ? (
          <div className="line warn">
            <span className="mono">{run.error}</span>
          </div>
        ) : null}
      </Card>

      {entryBlockedReason(run) ? (
        <Card
          title="这一轮没往下走"
          note="入口主动收手 —— 不是崩溃，也不是模型答得不好"
        >
          <div className="line warn">
            <Tag tone="warning">有意的</Tag>
            <span>{entryBlockedReason(run)}</span>
          </div>
        </Card>
      ) : null}

      {travelCancelled(run) ? (
        <Card title="这一趟取消了" note="你说「算了 / 不去了」—— 进行中的行程和槽位已经清掉">
          <div className="empty">
            这一轮没有材料、也没有行程：它只做了「把这一趟放下」这一件事。
            {Object.keys(run.detail).length > 0 ? '路由那一段在下面。' : ''}
          </div>
        </Card>
      ) : report !== null ? (
        <RunReport report={report} />
      ) : agent !== null ? (
        <AgentRunReport report={agent} />
      ) : travel !== null ? (
        <TravelRunReport report={travel} />
      ) : weekly !== null ? (
        <WeeklyRunReport report={weekly} />
      ) : reply !== null ? (
        <>
          <ReplyChain report={reply} />
          <ReplyRunReport report={reply} />
        </>
      ) : evaluation !== null ? (
        <EvalRunReport report={evaluation} />
      ) : (
        <Card title="这一轮的报告" note="detail 里存的那份原文">
          {Object.keys(run.detail).length === 0 ? (
            <div className="empty">
              这一轮没留下报告 ——
              {run.finished ? '它没跑到写报告那一步就结束了' : '它压根没跑到结尾'}
              （原因见上面那行）。
            </div>
          ) : (
            <>
              <div className="empty">
                这个入口（<span className="mono">{run.kind}</span>）没有专门的报告页，
                原样贴出来：
              </div>
              <pre className="raw">{JSON.stringify(run.detail, null, 2)}</pre>
            </>
          )}
        </Card>
      )}

      {/* 它自己查了什么（工具的每一条记录标着从哪来：RAG / 原话）。
          **跟回复链的「⑥ 调用链」同一份渲染**（`components/steps.tsx` 的 `toolLines`）。 */}
      {reply === null && toolCalls.length > 0 ? (
        <Card title="它查了什么" note="模型自己发起的工具调用 · 每条记录标着来源（RAG / 原话）">
          <div className="chain">
            {toolCalls.map((call, index) => (
              <Step
                key={`${call.round}-${index}-${call.name}`}
                kind={`第 ${call.round} 轮`}
                state={call.error ? 'warning' : 'done'}
                title={call.name}
                lines={toolLines(call)}
              />
            ))}
          </div>
        </Card>
      ) : null}

      {/* 入口怎么判的 / 怎么拆的 —— **跟回复链那两步同一份渲染**（`components/steps.tsx`），
          只是这条链没有链路可摆，就在这儿单独摆。**回复链那轮不摆**：它已经摆在自己
          链路的 ② ③ 里了，摆两次是同一件事说两遍。 */}
      {reply === null && (entryRouteTrace !== null || entryParseTrace !== null) ? (
        <Card title="入口怎么读的" note="[parser] 那一档：一次读全「走哪条链 + 替谁、关于什么」">
          <div className="chain">
            <Step kind="② 路由" {...routeStep(entryRouteTrace ?? undefined)} />
            <Step kind="③ 拆句" {...parseStep(entryParseTrace ?? undefined)} />
          </div>
        </Card>
      ) : null}

      <Card
        title="这一轮的调用"
        note={
          run.window_known
            ? `开始到结尾之间的调用，共 ${run.total_calls} 次` +
              // 列出来的有上限，超了就得说一声 —— 不然"共 300 次"底下摆 200 行
              // 像是漏了，而这是设计如此
              (run.total_calls > run.calls.length
                ? `（这里只列了最近 ${run.calls.length} 条）`
                : '') +
              ' · 点一行看 prompt / 响应原文'
            : '没有"结尾"那一刻，划不出这一轮的时间窗'
        }
      >
        {run.window_known ? (
          <>
            <StatList stats={run.stats} />
            <div className="separator" />
            <CallList calls={run.calls} />
          </>
        ) : (
          <div className="empty">
            这一轮没跑到结尾，划不出它的时间窗 —— 这时候"这段时间里的调用"是数不清的
            （从现在往回看，会把后面每一轮都算进来），所以这里空着。
            要按时间看那阵子发生了什么，去
            <a className="link" href="/">
              日志流
            </a>
            。
          </div>
        )}
      </Card>
    </>,
    <>
      <Pill>#{run.id}</Pill>
      {run.window_known ? <Pill>{run.total_calls} 次调用</Pill> : null}
    </>,
  )
}
