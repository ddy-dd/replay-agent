// 四件基础件：状态点、徽标、胶囊、卡片。形状和尺寸都是 harness 那四个组件的样子
// （StateDot / Tag / Pill / elevation-panel），样式在 styles/app.css 里。

import type { ReactNode } from 'react'

export type Tone = 'outline' | 'info' | 'success' | 'warning' | 'danger'

/** 状态点。颜色跟着 `data-state` 走（done/info/warning/error/idle）。 */
export function Dot({ state }: { state: string }) {
  return <span className="dot" data-state={state} aria-hidden="true" />
}

export function Tag({ tone = 'outline', children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className="tag" data-tone={tone}>
      {children}
    </span>
  )
}

/** 胶囊。给 href 就是链接，不给就是静态的标签。 */
export function Pill({
  href,
  current = false,
  title,
  children,
}: {
  href?: string
  current?: boolean
  title?: string
  children: ReactNode
}) {
  const attrs = { title, 'aria-current': current ? ('page' as const) : undefined }
  if (href) {
    return (
      <a className="pill" href={href} {...attrs}>
        {children}
      </a>
    )
  }
  return <span className="pill" {...attrs}>{children}</span>
}

export function Card({
  title,
  note,
  right,
  children,
}: {
  title: string
  note?: string
  right?: ReactNode
  children: ReactNode
}) {
  return (
    <section className="card">
      <div className="cardHead">
        <h2>{title}</h2>
        {note ? <span className="note">{note}</span> : null}
        {right ? <span className="spacer" /> : null}
        {right}
      </div>
      {children}
    </section>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>
}

export function Loading({ label = '读库里…' }: { label?: string }) {
  return <div className="loading">{label}</div>
}

/**
 * 出错就原样显示这句话 + 一个重试。
 *
 * **不兜底成空数据**：一张"今天没有调用"的空表和一个读库失败，看着都是零，
 * 但一个是事实、一个是故障 —— 混起来就会照着假数据做判断。
 */
export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error">
      <span>{message}</span>
      {onRetry ? (
        <button type="button" className="button" onClick={onRetry}>
          重试
        </button>
      ) : null}
    </div>
  )
}
