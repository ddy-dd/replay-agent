// 一次「我该怎么回」的报告：问了谁的哪句话、材料齐不齐、模型给了什么。
//
// **不动手重排材料**：这一轮吃的画像和上下文没进流水（库别处都有），所以这里
// 只有条数和版本号 —— 想说"它看到了什么"，去日志流按时间看那几次调用。
//
// 还有一条要摆明：refusal **不是失败**。它是模型对某个说法的否决（"这么说会伤人 /
// 不能这么发"），通常还会给替代候选 —— 有意的结果，不是它没干成。
// 认错、表白、拒绝人、谈钱、摊牌都不属于这一类，照常写。

import type { MemoryTrace, ReplyReport } from '../types'
import { Card, Dot, Tag } from './bits'

const MEMORY_MODE: Record<string, string> = {
  recall: '按这句话检索向量库',
  all: '按时间全带（没配嵌入）',
}

/** 这一轮带进 prompt 的旧事 —— 向量检索到底捞回来什么，看这里。 */
function MemoryCard({ memory }: { memory: MemoryTrace }) {
  const label = MEMORY_MODE[memory.mode] || memory.mode
  const stale = memory.mode === 'recall' && memory.indexed !== memory.total

  return (
    <Card
      title="从记忆里找到的"
      note={`${label} · ${memory.items.length} 条进 prompt / 一共 ${memory.total} 条`}
    >
      {memory.query ? (
        <div className="line">
          <span className="k">检索用的话</span>
          <span>{memory.query}</span>
        </div>
      ) : null}

      {stale ? (
        <div className="line warn">
          <Tag tone="warning">索引对不上</Tag>
          <span>
            {`索引里 ${memory.indexed} 条 / 事实表 ${memory.total} 条 —— 这次只查得到索引里有的那些；` +
              '灌一次索引（rag_cli ingest）就对齐了。'}
          </span>
        </div>
      ) : null}

      {memory.total === 0 ? (
        <div className="empty">这个人的记忆一条都没有 —— 先跑画像刷新（抽事实）。</div>
      ) : memory.items.length === 0 ? (
        <div className="empty">
          这次一条都没带进来：向量库里没有能用的旧事（或者都已经失效）。
        </div>
      ) : (
        memory.items.map((item, index) => (
          <div className="entry" key={`${item.fact_id}-${index}`}>
            <Dot state={item.score !== null ? 'done' : 'idle'} />
            <span className="entryText">
              {item.statement}
              <div className="dim">
                {item.observed_at || '（没记时间）'}
                {item.category ? ` · ${item.category}` : ''}
                {/* 分数只有向量检索那一路有；按时间全带不写 0 —— 那是"没算分" */}
                {item.score !== null ? ` · 相关度 ${item.score.toFixed(2)}` : ''}
                {item.fact_id ? ` · ${item.fact_id}` : ''}
              </div>
            </span>
          </div>
        ))
      )}

      {memory.dropped > 0 ? (
        <div className="dim">
          还有 {memory.dropped} 条没带进来（{memory.chars} 字上限 / 相关度下限）。
        </div>
      ) : null}
    </Card>
  )
}

export function ReplyRunReport({ report }: { report: ReplyReport }) {
  // 名字撞车（candidates 非空）是**有意的收尾**，不能同时再显示"模型那边什么都没回来"
  const nothing =
    report.suggestions.length === 0 &&
    !report.refusal &&
    !report.blocked_reason &&
    report.candidates.length === 0

  return (
    <>
      {/* 两种情况分开说：被挡住（群聊）和名字撞车（`blocked_reason` 是空的，
          但那次也没给建议）—— 两个都不该往下走，页面上得看得出是哪种。 */}
      {report.blocked_reason || report.candidates.length > 0 ? (
        <Card title="没给建议" note="这条路这一版走不通 —— 不是它答得不好">
          {report.blocked_reason ? (
            <div className="line warn">
              <Tag tone="warning">没跑</Tag>
              <span>{report.blocked_reason}</span>
            </div>
          ) : null}
          {report.candidates.length > 0 ? (
            <div className="line">
              <span className="k">撞车</span>
              <span>
                同时匹配到这几个会话，一个都没敢猜（发错人比不回答严重得多）：
                {report.candidates.map((name) => (
                  <div key={name}>· {name}</div>
                ))}
              </span>
            </div>
          ) : null}
        </Card>
      ) : null}

      {report.memory ? <MemoryCard memory={report.memory} /> : null}

      <Card title="候选" note="text 是会被原样发出去的那句，why 是它的根据">
        {report.refusal ? (
          <div className="line warn">
            <Tag tone="info">说明</Tag>
            <span>{report.refusal}</span>
          </div>
        ) : null}
        {report.suggestions.map((suggestion, index) => (
          <div key={`${suggestion.text}-${index}`} className="entry">
            <Dot state="done" />
            <span className="entryText">
              {suggestion.text}
              {suggestion.why ? <div className="dim">why：{suggestion.why}</div> : null}
            </span>
            <span className="entryMeta mono">{suggestion.text.length} 字</span>
          </div>
        ))}
        {nothing ? (
          <div className="empty">
            这一轮一条都没写出来，也没说明 —— 模型那边什么都没回来（模型名写错 / 配额用尽 /
            那句话它没看懂）。看上面那行有没有报错。
          </div>
        ) : null}
      </Card>
    </>
  )
}
