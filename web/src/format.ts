// 显示用的格式化。后端发的是原始数字和本地时间字符串，这一层只负责"怎么看着舒服"。
//
// 时间**只切片、不解析**：`2026-10-14 22:31:05` 这种不带时区的串交给
// `new Date()` 去解析，Safari 和 Chrome 给的答案不一样 —— 一个本机页面没必要
// 引进这种不确定性。

export const fmtInt = (value: number): string => value.toLocaleString('en-US')

/** 紧凑写法（跟 harness 的 token 计数一致）：517 / 12.2K / 1.2M */
export function fmtTokens(value: number): string {
  if (value < 1000) return String(value)
  if (value < 1_000_000) {
    const scaled = value / 1000
    return scaled >= 100 ? `${Math.round(scaled)}K` : `${scaled.toFixed(1)}K`
  }
  return `${(value / 1_000_000).toFixed(1)}M`
}

export const fmtPct = (value: number): string => `${Math.round(value * 100)}%`

/** `2026-10-14 22:31:05` → `10-14 22:31:05` */
export const stamp = (value: string): string => (value ? value.slice(5) : '—')

/** → `10-14 22:31` */
export const shortTime = (value: string): string => (value ? value.slice(5, 16) : '—')

/** 日期串原样（`2026-10-14`），空的就是「—」 */
export const day = (value: string): string => value || '—'

/** 柱状图下面那行短日期：`10-14` */
export const dayShort = (value: string): string => (value ? value.slice(5) : '—')

/** 一位小数，末尾的 .0 不显示（平均句长用） */
export function fmtLength(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

/**
 * 毫秒 → 人话（`820ms` / `42s` / `3m12s`）。
 *
 * `null` 是**没跑完，不知道跑了多久**（后端就是这么发的），显示「—」而不是
 * 「0ms」—— 后者看着像"一瞬间跑完了"，那是另一回事。
 */
export function fmtDuration(ms: number | null): string {
  if (ms === null) return '—'
  if (ms < 1000) return `${ms}ms`
  const seconds = Math.round(ms / 1000)
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`
}
