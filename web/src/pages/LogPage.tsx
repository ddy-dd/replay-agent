// 首页 = 日志流：每次调用一行，上面是筛选、按天、按用途分账。

import type { ReactNode } from 'react'

import { fetchLog, logQuery } from '../api'
import { Card, ErrorBox, Loading, Pill } from '../components/bits'
import { CallList } from '../components/CallRow'
import { DaysChart } from '../components/DaysChart'
import { FilterForm } from '../components/FilterForm'
import { StatList } from '../components/entries'
import { Shell } from '../components/Shell'
import { fmtInt, fmtTokens } from '../format'
import type { ContactBrief, Filters } from '../types'
import { useAsync } from '../useAsync'

/** 翻页链接：保留当前筛选，只换 offset */
function pageHref(filters: Filters, offset: number): string {
  return (
    '/' +
    logQuery({
      purpose: filters.purpose,
      contact: filters.contact,
      failed: filters.failed,
      days: filters.days,
      limit: filters.limit,
      offset,
    })
  )
}

export function LogPage({
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  // 直接用地址栏上的查询串去问接口 —— 地址栏就是这一页的状态，不另存一份
  const query = window.location.search
  const { data, error, loading, reload } = useAsync(() => fetchLog(query), [query])

  const shell = (body: ReactNode, right?: ReactNode) => (
    <Shell
      title="日志流"
      active="log"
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
  const right = (
    <>
      <Pill title="本页这些调用的 token 合计（输入 + 输出）；不是整个筛选结果的总数">
        {fmtTokens(page.tokens)} token（本页）
      </Pill>
      <Pill title="当前筛选下的调用总数">{fmtInt(page.total)} 次</Pill>
    </>
  )

  return shell(
    <>
      {!page.has_log ? (
        <Card title="这个库里还没有流水账">
          <div className="empty">
            表 <span className="mono">llm_call</span> 还没建起来 —— 说明一次带模型的活儿都没跑过
            （也可能是这一版刚加上记账，老数据里自然没有）。跑一轮画像刷新或 reply_cli，这里就有东西了。
          </div>
        </Card>
      ) : null}

      <Card title="筛选" note={page.filters.describe}>
        <FilterForm filters={page.filters} purposes={page.purposes} />
      </Card>

      <Card title={`近 ${page.days.length} 天`} note="每根柱子 = 那天的总 token；空的那天也留了位置">
        <DaysChart days={page.days} />
      </Card>

      <Card title="按用途分账" note="当前筛选下，花得多的排前面">
        <StatList stats={page.stats} />
      </Card>

      <Card
        title="每次调用"
        note={
          page.page_label +
          (page.filters.filtered ? `（库里一共 ${fmtInt(page.overall_total)} 条，这里是筛过的）` : '') +
          (page.failed ? ` · 本页失败 ${page.failed}` : '') +
          ' · 点一行看那次的 prompt / 响应原文'
        }
      >
        <CallList calls={page.rows} />
        <div className="statRow" style={{ marginTop: 12 }}>
          {page.has_previous ? (
            <Pill href={pageHref(page.filters, 0)}>« 最新</Pill>
          ) : null}
          {page.has_more ? (
            <Pill href={pageHref(page.filters, page.next_offset)}>更早的 »</Pill>
          ) : null}
        </div>
      </Card>
    </>,
    right,
  )
}
