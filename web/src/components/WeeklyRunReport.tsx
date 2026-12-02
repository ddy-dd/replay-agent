// weekly 那一轮的报告（`kind="weekly"`）：同步了多少、热度判了谁、渲了哪两张卡。
//
// 这三段要分开摆，因为都问过同一个问题："weekly 到底干了什么" —— 以前这一页落到
// 原始 json 上，看着就是"后端什么都没干"。dry run 和 `--apply` 也要分清：
// 前者不写卡，后者才花钱。

import type { ReactNode } from 'react'

import type { WeeklyReport } from '../types'
import { Card, Dot, Tag } from './bits'

/** 一行"标签 + 值"。数字全是报告里的，这一层不重算。 */
function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="kv">
      <span className="k">{label}</span>
      <span>{children}</span>
    </div>
  )
}

export function WeeklyRunReport({ report }: { report: WeeklyReport }) {
  return (
    <>
      <Card
        title="同步"
        note={report.applied ? '这一轮加了 --apply（状态和卡都真写）' : 'dry run：只报告，不推进状态、不写卡'}
      >
        <Row label="会话">
          {report.sessions_synced} 个（挡掉 {report.skipped} 个非真人会话）
        </Row>
        <Row label="消息">
          拉到 {report.messages_fetched} 条 · 新入库 {report.messages_saved} 条
        </Row>
        {report.sync_error ? (
          <div className="line warn">
            <Tag tone="warning">同步没成</Tag>
            <span>{report.sync_error}</span>
          </div>
        ) : null}
      </Card>

      <Card title="热度" note="按判据推进 rag_registry：连热四周进、连冷四周缩">
        <Row label="判定">{report.checked} 个人</Row>
        <Row label="状态动了">{report.moved} 个人</Row>
        {report.errors.length > 0 ? (
          <div style={{ marginTop: 8 }}>
            {report.errors.map(([name, error], index) => (
              <div key={`${name}-${index}`} className="entry">
                <Dot state="warning" />
                <span className="entryText">
                  <b>{name}</b>
                  <span className="dim">　{error}</span>
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="dim">没有算不成的人。</div>
        )}
      </Card>

      <Card title="渲卡" note="关系卡给「最近 7 天有事实」的人；我的画像满 30 天才重写">
        {report.composed === null ? (
          <div className="empty">
            dry run 不写卡 —— 加 <span className="mono">--apply</span> 才渲。
          </div>
        ) : (
          <>
            <Row label="关系卡">
              新写 {report.composed} 张
              {report.compose_unchanged
                ? ` · 沿用上一版 ${report.compose_unchanged} 张`
                : ''}
            </Row>
            {report.composed_names.length > 0 ? (
              <div className="dim">名单：{report.composed_names.join('、')}</div>
            ) : (
              <div className="dim">最近 7 天没人更新过事实，这一周不用渲。</div>
            )}
            <Row label="我的画像">
              {report.user_profile_version === null
                ? '这一轮没碰'
                : report.user_profile_version === 0
                  ? '没渲成（也没有上一版可沿用）'
                  : report.user_composed
                    ? `新写了一版 v${report.user_profile_version}`
                    : `沿用 v${report.user_profile_version}（还没到 30 天）`}
            </Row>
          </>
        )}
      </Card>
    </>
  )
}
