// 路由。**没有装 react-router**：这个页面一共六条地址，自己认一下比引一个库好懂。
//
// 跳转一律用普通 `<a href>`（整页刷新）。这个页面每个数字都来自一次 SQL 查询，
// 客户端路由能省下的那点时间根本不值得 —— 而且刷新之后"地址栏就是真相"，
// 复制给别人、刷新、后退，行为都跟直觉一致。

export type Route =
  | { name: 'log'; search: URLSearchParams }
  | { name: 'contacts' }
  | { name: 'contact'; sessionId: string; version?: number }
  | { name: 'runs' }
  | { name: 'run'; runId: number }
  | { name: 'me' }
  | { name: 'notfound'; path: string }

/** 整数要**认全**才作数：`Number.parseInt` 会把 `1e5` 读成 1、`12abc` 读成 12，
 *  于是地址栏写着 `1e5`、页面显示第 1 轮，而"地址栏就是真相"就破了。后端
 *  （`server.py` 的 `_int`）用的是严格 `int()`，两边对"什么是一个 id"得是同一个答案。 */
const WHOLE_NUMBER = /^\d+$/

/**
 * 解 URL 里那段文本。**解不开就把原文交出去。**
 *
 * `/contact/100%` 这种残破的百分号转义会让 `decodeURIComponent` 当场抛 `URIError`，
 * 而路由是在渲染里读的（`App.tsx`）—— 抛出去就是整页白屏，这个页面没有错误边界，
 * 也不打算为它引一个。交出去之后后端查不到会 404，页面上原样显示"没有这个会话"，
 * 比白屏强得多。
 */
function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

export function readRoute(): Route {
  const { pathname, search } = window.location
  const params = new URLSearchParams(search)
  if (pathname === '/' || pathname === '/index.html') return { name: 'log', search: params }
  if (pathname === '/contacts') return { name: 'contacts' }
  if (pathname === '/runs') return { name: 'runs' }
  if (pathname === '/me') return { name: 'me' }
  if (pathname.startsWith('/run/')) {
    const raw = pathname.slice('/run/'.length)
    // 不是一个整数就当没有这个页面（`/api/run/abc` 那边也是 404）
    if (WHOLE_NUMBER.test(raw)) return { name: 'run', runId: Number(raw) }
    return { name: 'notfound', path: pathname }
  }
  if (pathname.startsWith('/contact/')) {
    // location.pathname 拿到的是**编码过的**（中文会话名会变成 %E5%..），自己解一次
    const sessionId = safeDecode(pathname.slice('/contact/'.length))
    const raw = params.get('version')
    const version = raw && WHOLE_NUMBER.test(raw) ? Number(raw) : Number.NaN
    return { name: 'contact', sessionId, version: Number.isFinite(version) ? version : undefined }
  }
  return { name: 'notfound', path: pathname }
}

export const contactHref = (sessionId: string): string => `/contact/${encodeURIComponent(sessionId)}`

export const runHref = (runId: number): string => `/run/${runId}`
