// 取数。五个接口，全都只读（后端那边连的库都是 mode=ro 打开的）。
//
// 一律写相对路径 `/api/...`：开发时 Vite 代理到 Python（见 vite.config.ts），
// 构建后由 Python 自己发 —— 同一份代码两种跑法。
//
// 出错时后端回的是 `{error: "..."}` 加一个非 200 状态码，这里把它翻成异常，
// 页面上原样显示。**不重试、不兜底成空数据** —— 一个自己看的页面，
// 出错了就该看见错，不该看见一张"今天没调用"的空表。

import type {
  ContactBrief,
  ContactPage,
  LogPage,
  MeResponse,
  RunListPage,
  RunPage,
} from './types'

export class ApiError extends Error {}

async function getJson<T>(url: string): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, { headers: { accept: 'application/json' } })
  } catch (e) {
    throw new ApiError(`连不上服务（${String(e)}）—— Python 那边还在跑吗？`)
  }
  let payload: unknown
  try {
    payload = await response.json()
  } catch {
    throw new ApiError(`${response.status} ${response.statusText}：回来的不是 JSON`)
  }
  if (!response.ok) {
    const message =
      typeof payload === 'object' && payload !== null && 'error' in payload
        ? String((payload as { error: unknown }).error)
        : `${response.status} ${response.statusText}`
    throw new ApiError(message)
  }
  return payload as T
}

/** 把筛选条件拼成查询串。空的、0 的都不带上 —— 地址栏短一点，肉眼看得出筛了什么。 */
export function logQuery(params: Record<string, string | number | boolean>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === '' || value === false || value === 0) continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const fetchLog = (query: string): Promise<LogPage> => getJson<LogPage>(`/api/log${query}`)

export const fetchContacts = (): Promise<ContactBrief[]> =>
  getJson<{ contacts: ContactBrief[] }>('/api/contacts').then((data) => data.contacts)

export const fetchContact = (sessionId: string, version?: number): Promise<ContactPage> =>
  getJson<ContactPage>(
    `/api/contact/${encodeURIComponent(sessionId)}${version ? `?version=${version}` : ''}`,
  )

export const fetchRuns = (): Promise<RunListPage> => getJson<RunListPage>('/api/runs')

export const fetchRun = (runId: number): Promise<RunPage> => getJson<RunPage>(`/api/run/${runId}`)

export const fetchMe = (): Promise<MeResponse> => getJson<MeResponse>('/api/me')
