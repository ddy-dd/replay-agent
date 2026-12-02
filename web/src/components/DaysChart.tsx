// 按天的柱状图：柱子高度 = 那天的总 token。
//
// **没调用的那天照样占一根柱子**（画成矮矮的灰条）：把空的那天抹掉，图上就变成
// "天天都在花"，一眼看不出哪天断过。

import { fmtInt, dayShort } from '../format'
import type { DayBucket } from '../types'

const MAX_BAR = 48

export function DaysChart({ days }: { days: DayBucket[] }) {
  if (days.length === 0) return <div className="empty">还没有按天的数据</div>
  // 峰值当 100%：一个自己看的图，绝对刻度没意义 —— 要看的是"哪几天高、有没有断"
  const peak = Math.max(...days.map((entry) => entry.tokens), 1)
  return (
    <div className="days">
      {days.map((entry) => (
        <div
          key={entry.day}
          className="day"
          title={`${entry.day}：${entry.calls} 次调用 · ${fmtInt(entry.tokens)} token`}
        >
          <div
            className="bar"
            data-zero={entry.calls === 0}
            style={{ height: `${Math.max(Math.round((entry.tokens / peak) * MAX_BAR), 3)}px` }}
          />
          <div className="cap">{dayShort(entry.day)}</div>
        </div>
      ))}
    </div>
  )
}
