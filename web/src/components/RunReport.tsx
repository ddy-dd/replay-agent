// 一轮 daily 任务的报告：这一步一步干了什么、哪些人被挡在门外。
//
// **数字全部来自报告本身**（后端 `run_detail` 原样存的那份，字段名就是 `DailyReport`
// 的），这一层不重算、不补零：报告里没有的（比如"这一轮没跑画像"），就明说没有。

import { Card, Dot, Pill } from './bits'
import type { DailyReport, ContactRow, EpisodeResult } from '../types'

/** 底册里的一个人：名字用后端算好的那个（备注 → 昵称 → wxid），wxid 摆在后面。 */
function People({ rows, state = 'info' }: { rows: ContactRow[]; state?: string }) {
  return (
    <>
      {rows.map((person) => (
        <div key={person.username} className="entry">
          <Dot state={state} />
          <span className="entryText">
            <b>{person.display_name}</b>
            <span className="dim mono">　{person.username}</span>
          </span>
        </div>
      ))}
    </>
  )
}

/** 名字 + 原因/错误的两列。挡掉的会话、探测失败的人都是这个形状。 */
function Reasons({ rows, state }: { rows: [string, string][]; state: string }) {
  return (
    <>
      {rows.map(([name, reason], index) => (
        <div key={`${name}-${index}`} className="entry">
          <Dot state={state} />
          <span className="entryText">
            <b>{name}</b>
            <span className="dim">　{reason}</span>
          </span>
        </div>
      ))}
    </>
  )
}

function ContactResult({ item }: { item: EpisodeResult }) {
  const state = item.skipped_reason ? 'idle' : item.episodes_failed ? 'warning' : 'done'
  return (
    <div className="entry">
      <Dot state={state} />
      <span className="entryText">
        <b>{item.display_name}</b>
        {item.is_group ? <span className="dim">（群）</span> : null}
        {item.profile_version > 0 ? (
          <span className="dim mono">　v{item.profile_version}</span>
        ) : null}
        {item.skipped_reason ? <div className="dim">跳过：{item.skipped_reason}</div> : null}
        {item.warnings.map((warning) => (
          <div key={warning} className="dim">
            ⚠ {warning}
          </div>
        ))}
      </span>
      <span className="entryMeta mono">
        分析 {item.episodes_analyzed} 片段 · 新增 {item.facts_saved} 条事实
        {/* 老报告没有这两个键：没说的事就不摆，别把"没有"说成 0 */}
        {typeof item.facts_forgotten === 'number' && item.facts_forgotten > 0
          ? ` · 顶掉旧事实 ${item.facts_forgotten}`
          : ''}
        {typeof item.profile_rendered === 'boolean' && item.profile_rendered
          ? ' · 重渲了卡'
          : ''}
        {' · 欠 '}
        {item.episodes_remaining}
        {item.episodes_failed > 0 ? ` · 失败 ${item.episodes_failed}` : ''}
      </span>
    </div>
  )
}

/**
 * 报告里那几段。**空着的那几段就不摆** —— 一屏"没有"会把真正要看的那一行淹掉。
 * （"没有"和"这一轮压根没跑到这一步"是两回事，后者由上面那行状态说。）
 */
export function RunReport({ report }: { report: DailyReport }) {
  // `?? null`：JSON 里没有这个键时是 undefined，`=== null` 会漏掉它
  const refresh = report.refresh ?? null
  // 记忆索引那一步是后加的：老报告里没有这几个键。**认不出就不摆** ——
  // 摆成"0 个人"会让人以为那一轮跑了但什么都没嵌。
  const memory =
    typeof report.memory_indexed === 'number'
    && typeof report.memory_facts === 'number'
    && typeof report.memory_calls === 'number'
    && typeof report.memory_skipped === 'string'
      ? {
          indexed: report.memory_indexed,
          facts: report.memory_facts,
          calls: report.memory_calls,
          skipped: report.memory_skipped,
        }
      : null
  return (
    <>
      <Card title="这一轮的账" note="报告里存的就是这几个数（字段名跟 daily 那边一模一样）">
        <div className="evidence">
          <div>
            <span className="k">底册</span>
            共 {report.book_total} 人
          </div>
          <div>
            <span className="k">名单</span>
            {report.recent.length} 人（最近 {report.recent_days} 天有联系）
          </div>
          <div>
            <span className="k">探测</span>
            {report.probed > 0
              ? `查了 ${report.probed} 人：有记录 ${report.probe_found}、从没聊过 ${report.probe_empty}、失败 ${report.probe_failed.length}`
              : '这一轮没探（之前都探过了）'}
          </div>
          <div>
            <span className="k">还欠探测</span>
            {report.probed_remaining} 人
          </div>
          {report.user_profile_version > 0 ? (
            <div>
              <span className="k">我的画像</span>v{report.user_profile_version}
            </div>
          ) : null}
        </div>
      </Card>

      <Card title="画像" note="这一轮给名单上的人建卡的结果">
        {refresh === null ? (
          <div className="empty">
            {report.llm_missing
              ? '没配模型 key —— 这一轮只更新了底册，画像那两步跳过了'
              : '这一轮没跑画像'}
          </div>
        ) : (
          <div className="statRow">
            <Pill>刷了 {refresh.contacts_refreshed} 个联系人</Pill>
            <Pill>分析片段 {refresh.episodes_analyzed}</Pill>
            <Pill>新增事实 {refresh.facts_saved}</Pill>
            <Pill>还欠 {refresh.backlog} 个片段</Pill>
            {refresh.episodes_failed > 0 ? (
              <Pill>失败 {refresh.episodes_failed}（下轮重试）</Pill>
            ) : null}
          </div>
        )}
      </Card>

      {memory !== null ? (
        <Card title="细节记忆（RAG）" note="把事实嵌进向量索引，回复时按相关性召回">
          {memory.skipped ? (
            <div className="empty">这一轮没灌索引：{memory.skipped}</div>
          ) : (
            <div className="statRow">
              <Pill>灌了 {memory.indexed} 个人</Pill>
              <Pill>嵌 {memory.facts} 条事实</Pill>
              <Pill>{memory.calls} 次嵌入调用</Pill>
            </div>
          )}
        </Card>
      ) : null}

      <Card title="新联系人" note={`底册这次新加的（共 ${report.newcomers.length} 个）`}>
        {report.newcomers.length === 0 ? (
          <div className="empty">这轮没有新联系人</div>
        ) : (
          <People rows={report.newcomers} />
        )}
      </Card>

      {report.skipped_contacts.length > 0 ? (
        <Card
          title="挡掉的"
          note={`${report.skipped_contacts.length} 个 —— 公众号 / 系统会话 / 群，不给它们建画像`}
        >
          <Reasons rows={report.skipped_contacts} state="idle" />
        </Card>
      ) : null}

      {report.probe_failed.length > 0 ? (
        <Card
          title="探测失败的"
          note={`${report.probe_failed.length} 个 —— 探测失败不等于没聊过：没被记成「从没聊过」，下轮会自动重试`}
        >
          <Reasons rows={report.probe_failed} state="error" />
        </Card>
      ) : null}

      {refresh !== null && refresh.results.length > 0 ? (
        <Card title="每个联系人" note="这一轮真正动手刷的那几个">
          {refresh.results.map((item) => (
            <ContactResult key={item.session_id} item={item} />
          ))}
        </Card>
      ) : null}

      {report.warnings.length > 0 ? (
        <Card title="提醒" note="命令行也打过一份，但那份在定时器那边">
          {report.warnings.map((warning) => (
            <div key={warning} className="line warn">
              <span>{warning}</span>
            </div>
          ))}
        </Card>
      ) : null}
    </>
  )
}
