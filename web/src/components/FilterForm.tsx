// 筛选表单。**用真的 `<form method="get">`**：提交就是一次跳转，筛选条件落在
// 地址栏上 —— 刷新、后退、把地址发给别人，看到的都是同一页。
//
// 输入框是非受控的（defaultValue）：这一页的数据全靠这一跳，盯着每次按键重渲染
// 没有意义，反而要写一堆同步代码。

import type { Filters } from '../types'

const DAY_OPTIONS: [number, string][] = [
  [0, '不限时间'],
  [1, '今天'],
  [3, '最近 3 天'],
  [7, '最近 7 天'],
  [30, '最近 30 天'],
]

export function FilterForm({ filters, purposes }: { filters: Filters; purposes: string[] }) {
  return (
    <form className="filters" method="get" action="/">
      <select name="purpose" defaultValue={filters.purpose}>
        <option value="">全部用途</option>
        {/* 选项取**库里出现过的**用途，不是写死一份：写死的话，将来改了 purpose
            的写法（比如把 compose 拆成两档）下拉里就选不到 */}
        {purposes.map((purpose) => (
          <option key={purpose} value={purpose}>
            {purpose}
          </option>
        ))}
      </select>
      <input
        type="text"
        name="contact"
        placeholder="联系人（人名，空的就都看）"
        defaultValue={filters.contact}
      />
      <select name="days" defaultValue={String(filters.days)}>
        {DAY_OPTIONS.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
      <label className="checkbox">
        <input type="checkbox" name="failed" value="1" defaultChecked={filters.failed} />
        只看失败的
      </label>
      <button type="submit">筛选</button>
      <a className="pill" href="/">
        重置
      </a>
    </form>
  )
}
