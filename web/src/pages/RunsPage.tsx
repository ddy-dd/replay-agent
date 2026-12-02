// 任务流水：最近几轮各自干了什么、跑了多久、有没有跑完。
//
// 为什么单看这一页：**"这一轮干了什么"不在调用账里** —— 一轮任务有一大半步骤
// 压根不调模型（刷通讯录、探每个人最后一条消息是几点、定名单），一行调用都留不下。
// 而"今晚为什么没刷妈妈"的答案多半就在那几步里。所以这里是 `job_run`，不是 `llm_call`。

import type { ReactNode } from 'react'

import { fetchRuns } from '../api'
import { Card, Dot, ErrorBox, Loading, Pill, Tag } from '../components/bits'
import { Shell } from '../components/Shell'
import { fmtDuration, stamp } from '../format'
import { runHref } from '../router'
import { filterRuns, runKindCounts, runState, runSummary } from '../runs'
import type { ContactBrief } from '../types'
import { useAsync } from '../useAsync'

/** 只看某一类入口的链接。空 = 全部。 */
function kindHref(kind: string): string {
  return kind ? `/runs?kind=${encodeURIComponent(kind)}` : '/runs'
}

export function RunsPage({
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  const { data, error, loading, reload } = useAsync(fetchRuns, [])
  // 筛哪个入口写在地址里（跟日志流那一页一个做法）：刷新、复制给别人、后退都对得上
  const kind = new URLSearchParams(window.location.search).get('kind') ?? ''

  const shell = (body: ReactNode, right?: ReactNode) => (
    <Shell
      title="任务流水"
      active="runs"
      right={right}
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
    >
      {body}
    </Shell>
  )

  if (loading) return shell(<Loading />)
  if (error || !data) return shell(<ErrorBox message={error || '没有数据'} onRetry={reload} />)

  const page = data
  const rows = filterRuns(page.rows, kind)
  const kinds = runKindCounts(page.rows)
  // 这两个数只数了列出来的这几轮（后端 `RunListPage` 也是这么算的）——
  // 所以说的时候带上"最近 N 轮"，别说成"库里一共这么多"。
  const right = (
    <>
      {page.unfinished > 0 ? (
        <Tag tone="warning">
          最近 {page.rows.length} 轮里 {page.unfinished} 轮没跑到结尾
        </Tag>
      ) : null}
      {page.failed > 0 ? (
        <Tag tone="danger">
          最近 {page.rows.length} 轮里 {page.failed} 轮炸了
        </Tag>
      ) : null}
      <Pill>{page.rows.length} 轮</Pill>
    </>
  )

  if (!page.has_runs) {
    return shell(
      <Card title="这个库里还没有任务流水">
        <div className="empty">
          表 <span className="mono">job_run</span> 还没建起来 —— 说明一轮任务都还没跑过
          （也可能是这一版刚加上这张表，老数据里自然没有）。跑一轮就有了：
          <div className="mono">python -m src.main</div>
        </div>
      </Card>,
      right,
    )
  }

  return shell(
    <Card
      title={kind ? `最近 ${page.rows.length} 轮里的 ${rows.length} 轮「${kind}」` : `最近 ${page.rows.length} 轮`}
      note="从新到旧 · 点一行看那一轮干了什么（报告、被挡掉的、这轮的调用）"
      right={
        // 只列**这一页里真出现过的**入口（从新到旧）：列一堆没人跑过的入口，
        // 点进去只会看到空列表
        kinds.length > 1 ? (
          <span className="filters">
            <Pill href={kindHref('')} current={!kind}>
              全部 {page.rows.length}
            </Pill>
            {kinds.map((item) => (
              <Pill
                key={item.kind}
                href={kindHref(item.kind)}
                current={kind === item.kind}
              >
                {item.kind} {item.count}
              </Pill>
            ))}
          </span>
        ) : null
      }
    >
      {rows.length === 0 ? (
        <div className="empty">
          {page.rows.length === 0 ? (
            <>
              这张表还是空的 —— 还没跑过一轮任务。跑一轮就有东西了：
              <span className="mono"> python -m src.main</span>
            </>
          ) : (
            <>
              最近 {page.rows.length} 轮里没有「{kind}」这一类。上面那颗「全部」能看所有入口。
            </>
          )}
        </div>
      ) : (
        rows.map((run) => (
          <a key={run.id} className="runRow" href={runHref(run.id)}>
            <span className="logTime">{stamp(run.started_at)}</span>
            <Dot state={runState(run)} />
            <span className="logPurpose">{run.kind}</span>
            <span className="logWho mono">#{run.id}</span>
            <span className="logSummary">{runSummary(run)}</span>
            <span className="logNum">{fmtDuration(run.elapsed_ms)}</span>
          </a>
        ))
      )}
    </Card>,
    right,
  )
}
