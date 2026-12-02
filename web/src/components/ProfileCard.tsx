// 画像卡：证据 / 基础 / 场景 / 态度 / 客观统计。
//
// 顺序是有讲究的：**证据在最前面**。一张卡可不可信，先看它踩在多少东西上 ——
// 把结论摆在最前面、证据藏在最后，读的人就会先信了再说。

import { day, fmtLength, fmtPct, shortTime } from '../format'
import type { Profile } from '../types'
import { Dot, Tag } from './bits'

/** 没转写的语音最多摆几条位置 —— 超过这个数就只说条数（把它们全列出来是噪音） */
const POSITION_SHOWN = 5

export function ProfileCard({ profile }: { profile: Profile }) {
  const { stats, attitude, evidence, chat } = profile
  const positions = (stats.their_untranscribed_voice_at ?? []).slice(0, POSITION_SHOWN)

  return (
    <>
      <div className="evidence">
        <div>
          <span className="k">证据</span>
          {evidence.messages} 条消息 · {evidence.episodes} 个片段 · {evidence.facts} 条事实
        </div>
        <div>
          <span className="k">可信度</span>
          {profile.confidence_label}
        </div>
        <div>
          <span className="k">覆盖</span>
          {day(evidence.from)} ~ {day(evidence.to)}
        </div>
        <div>
          <span className="k">这个聊天</span>
          {stats.messages} 条 · {day(chat.first_message_at)} ~ {day(chat.last_message_at)}
        </div>
      </div>

      <div className="cardHead" style={{ marginTop: 14 }}>
        <h2>基础</h2>
      </div>
      {profile.basic_facts.length === 0 ? (
        <div className="empty">还没有基础结论</div>
      ) : (
        profile.basic_facts.map((fact) => (
          <div key={fact.statement} className="entry">
            <span className="entryText">{fact.statement}</span>
            <span className="entryMeta">
              支撑 {fact.support} · {fact.confidence_label}
            </span>
          </div>
        ))
      )}

      <div className="cardHead" style={{ marginTop: 14 }}>
        <h2>场景</h2>
        {profile.scenes.length > 0 ? <span className="note">权重 = 近因加权占比</span> : null}
      </div>
      {profile.scenes.length === 0 ? (
        <div className="empty">还没分析出场景</div>
      ) : (
        profile.scenes.map((facet) => (
          <div key={facet.label} className="facet">
            <div className="facetHead">
              <Dot state="info" />
              <span>{facet.label}</span>
              <Tag tone="info">
                权重 {facet.weight.toFixed(2)} {facet.trend}
              </Tag>
              <span className="spacer" />
              <span className="entryMeta mono">
                {facet.message_count} 条（近 7 天 {facet.recent_count}）· 事实 {facet.fact_count} 条 ·
                置信 {facet.confidence_label}
              </span>
            </div>
            {facet.description ? (
              <div className="line">
                <span className="k">TA</span>
                <span>{facet.description}</span>
              </div>
            ) : null}
            {facet.my_response ? (
              <div className="line">
                <span className="k">我该</span>
                <span>{facet.my_response}</span>
              </div>
            ) : null}
            {facet.notes.map((note, index) => (
              <div key={`${note}-${index}`} className="line">
                <span className="k">备注</span>
                <span>{note}</span>
              </div>
            ))}
          </div>
        ))
      )}

      <div className="cardHead" style={{ marginTop: 14 }}>
        <h2>态度</h2>
      </div>
      {attitude === null ? (
        <div className="empty">还没渲染出来</div>
      ) : (
        <div className="kv">
          {(
            [
              ['关系', attitude.relationship],
              ['亲疏', attitude.closeness],
              ['我的态度', attitude.my_stance],
              ['典型回法', attitude.my_typical_reply],
            ] as const
          )
            .filter(([, value]) => value)
            .map(([label, value]) => (
              <span key={label} style={{ display: 'contents' }}>
                <span className="k">{label}</span>
                <span>{value}</span>
              </span>
            ))}
          {(
            [
              ['我的边界', attitude.boundaries],
              ['未了的事', attitude.open_loops],
            ] as const
          )
            .filter(([, items]) => items.length > 0)
            .map(([label, items]) => (
              <span key={label} style={{ display: 'contents' }}>
                <span className="k">{label}</span>
                <span>
                  {items.map((item) => (
                    <div key={item}>· {item}</div>
                  ))}
                </span>
              </span>
            ))}
        </div>
      )}

      <div className="cardHead" style={{ marginTop: 14 }}>
        <h2>客观统计</h2>
        <span className="note">整个聊天，代码算的</span>
      </div>
      <div className="kv">
        <span className="k">条数</span>
        <span className="mono">
          我 {stats.my_messages} / TA {stats.their_messages}
        </span>
        <span className="k">平均句长</span>
        <span className="mono">
          我 {fmtLength(stats.my_avg_length)} 字 / TA {fmtLength(stats.their_avg_length)} 字
        </span>
        <span className="k">我的短回复</span>
        <span className="mono">
          ≤3 字占 {fmtPct(stats.my_short_reply_ratio)}，含表情 {fmtPct(stats.my_emoji_rate)}
        </span>
      </div>
      {/* 这一条得摆在明面上：语音/图片占比高的时候，"TA 话少"多半是我们看不见，
          不是 TA 冷淡 —— 这是这张卡最容易悄悄翻车的地方 */}
      {stats.their_opaque_ratio >= 0.3 ? (
        <div className="line warn" style={{ marginTop: 8 }}>
          <Tag tone="warning">注意</Tag>
          <span>
            TA 有 {fmtPct(stats.their_opaque_ratio)} 的消息是语音/图片/文件，内容看不到 ——
            这张卡对 TA 的覆盖不完整
          </span>
        </div>
      ) : null}
      {/* 待办：语音转写要人动手（点开那个聊天，微信才会把转写写进本地库）。
          所以光说"有几条"没用，得说得出**在哪几条** —— 不然还得自己去翻聊天记录。
          时间点是切片显示的本地串，最多摆 5 个，剩下的说个数。 */}
      {stats.their_untranscribed_voice > 0 ? (
        <div className="line warn" style={{ marginTop: 8 }}>
          <Tag tone="warning">待办</Tag>
          <span>
            还有 {stats.their_untranscribed_voice} 条语音没转写
            {positions.length > 0 ? `（${positions.map(shortTime).join('、')}）` : ''}
            —— 在微信里点开这个聊天，微信转完下次同步就补上了
          </span>
        </div>
      ) : null}
    </>
  )
}
