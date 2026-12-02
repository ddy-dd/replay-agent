// 两种"一行一条"的列表：按用途分账、事实。
// 形状都是 harness 的 sessionRow（一行里 [状态点] [文本占满] [右侧数字]）。

import { fmtTokens } from '../format'
import type { CallStat, FactRow } from '../types'
import { Dot } from './bits'

export function StatList({ stats }: { stats: CallStat[] }) {
  if (stats.length === 0) return <div className="empty">这段时间没有调用</div>
  return (
    <>
      {stats.map((stat) => (
        <div key={stat.purpose} className="entry">
          <Dot state={stat.failed ? 'error' : 'done'} />
          <span className="entryText">
            {stat.purpose}
            {stat.failed ? <span className="dim"> 　失败 {stat.failed}</span> : null}
          </span>
          {/* 命中率只作参考：真花的是"未命中"那部分（见后端 CallStat.hit_rate） */}
          <span className="entryMeta mono">
            {stat.calls} 次 · {fmtTokens(stat.total_tokens)} token（未命中{' '}
            {fmtTokens(stat.cache_miss_tokens)}）
          </span>
        </div>
      ))}
    </>
  )
}

export function FactRows({ facts }: { facts: FactRow[] }) {
  if (facts.length === 0) return <div className="empty">没有</div>
  return (
    <>
      {facts.map((fact, index) => (
        <div key={`${fact.statement}-${index}`} className="entry">
          <Dot state="info" />
          <span className="entryText">
            {fact.statement}
            <span className="dim">
              　{fact.category} / {fact.scene} / {fact.subject}
            </span>
          </span>
          <span className="entryMeta mono">{fact.observed_at} 观察到</span>
        </div>
      ))}
    </>
  )
}

