import { useCallback, useEffect, useState } from 'react'

export type Loaded<T> = {
  data: T | null
  /** 出错就原样显示这句话，不兜底成空数据 —— 空表看着像"没有"，那是两回事 */
  error: string
  loading: boolean
  /** 再拉一次（出错页上那个"重试"按钮用它） */
  reload: () => void
}

/**
 * 拉一次数据。
 *
 * `alive` 那个开关是给 React 18 的严格模式用的：开发模式下 effect 会跑两遍，
 * 不挡住的话第一遍的回调会往已经换过的页面上写状态。
 */
export function useAsync<T>(load: () => Promise<T>, deps: unknown[]): Loaded<T> {
  const [state, setState] = useState<Omit<Loaded<T>, 'reload'>>({
    data: null,
    error: '',
    loading: true,
  })
  const [tick, setTick] = useState(0)
  const reload = useCallback(() => setTick((n) => n + 1), [])

  useEffect(() => {
    let alive = true
    setState({ data: null, error: '', loading: true })
    load()
      .then((data) => {
        if (alive) setState({ data, error: '', loading: false })
      })
      .catch((e: unknown) => {
        if (alive) {
          setState({ data: null, error: e instanceof Error ? e.message : String(e), loading: false })
        }
      })
    return () => {
      alive = false
    }
    // deps 由调用方给：这里不替它猜依赖，猜错了就是"数据不刷新"这种难查的毛病
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])

  return { ...state, reload }
}
