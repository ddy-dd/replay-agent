// 我的画像：我自己是什么样的人 —— 风格基线 + 关系化差异。
//
// 跟联系人画像卡一个规矩：**证据在最前面**（踩在多少条消息、多少个联系人上），
// 结论在后面。这里比别人那张卡更值得强调一句：风格那一栏是**代码统计**出来的，
// 不是模型编的 —— 所以它摆得比其他结论靠前。

import type { ReactNode } from 'react'

import { fetchMe } from '../api'
import { Card, Dot, ErrorBox, Loading, Pill, Tag } from '../components/bits'
import { Shell } from '../components/Shell'
import { fmtLength, fmtPct, stamp } from '../format'
import { contactHref } from '../router'
import type { ContactBrief, MeAttitude, MeProfile, MeStyle } from '../types'
import { useAsync } from '../useAsync'

/** 语气词 / 高频短语：`啊 12 · 吧 9`。空着的那一段不摆。 */
function Words({ rows }: { rows: { text: string; count: number }[] }) {
  return <>{rows.map((row) => `${row.text} ${row.count}`).join(' · ')}</>
}

function StyleBlock({ style }: { style: MeStyle }) {
  return (
    <>
      <div className="kv">
        <span className="k">统计了</span>
        <span className="mono">
          我发的 {style.messages} 条（覆盖 {style.contacts_covered} 个会话）
        </span>
        <span className="k">平均句长</span>
        <span className="mono">{fmtLength(style.avg_length)} 字</span>
        <span className="k">我的习惯</span>
        <span className="mono">
          ≤3 字占 {fmtPct(style.short_reply_ratio)} · 含表情 {fmtPct(style.emoji_rate)} · 发问{' '}
          {fmtPct(style.question_rate)}
        </span>
      </div>

      <div className="cardHead" style={{ marginTop: 14 }}>
        <h2>口头禅</h2>
        <span className="note">还是代码数的：我自己的话里出现最多的那几个</span>
      </div>
      {style.particles.length === 0 && style.phrases.length === 0 ? (
        <div className="empty">我的消息还不够多，统计不出口头禅</div>
      ) : (
        <>
          {style.particles.length > 0 ? (
            <div className="line">
              <span className="k">语气词</span>
              <span>
                <Words rows={style.particles} />
              </span>
            </div>
          ) : null}
          {style.phrases.length > 0 ? (
            <div className="line">
              <span className="k">高频短语</span>
              <span>
                <Words rows={style.phrases} />
              </span>
            </div>
          ) : null}
        </>
      )}
    </>
  )
}

/**
 * 「我对每个人」—— 全局画像只说了我整体什么样；这一栏是**一个个具体的人**。
 * 内容是关系卡上的 attitude 那一段，跟联系人页看到的是同一份（不另算一套）。
 * 卡片按 7 天重渲，所以这里的 `updated_at` 可能是几天前 —— 那是对的，不是过期。
 */
export function AttitudesCard({ attitudes }: { attitudes: MeAttitude[] }) {
  return (
    <Card
      title="我对每个人"
      note="关系卡上那一段：关系、亲疏、我通常怎么回。跟点进联系人页看到的是同一份"
    >
      {attitudes.length === 0 ? (
        <div className="empty">还没有任何一张关系卡带上「我对TA的看法」</div>
      ) : (
        attitudes.map((item) => (
          <div key={item.session_id} className="entry">
            <Dot state="info" />
            <span className="entryText">
              <a className="link" href={contactHref(item.session_id)}>
                {item.display_name}
              </a>
              {item.relationship || item.closeness ? (
                <span className="dim">
                  {' '}
                  · {[item.relationship, item.closeness].filter(Boolean).join(' / ')}
                </span>
              ) : null}
              {item.my_stance ? <div>{item.my_stance}</div> : null}
              {item.my_typical_reply ? (
                <div className="dim">我通常：{item.my_typical_reply}</div>
              ) : null}
              {item.boundaries.length > 0 ? (
                <div className="dim">边界：{item.boundaries.join('；')}</div>
              ) : null}
              {item.open_loops.length > 0 ? (
                <div className="dim">还欠着：{item.open_loops.join('；')}</div>
              ) : null}
            </span>
            <span className="entryMeta mono">{stamp(item.updated_at)}</span>
          </div>
        ))
      )}
    </Card>
  )
}

/** 有画像时的那几块。单独一个（不是嵌在页面里）：它只认「一份画像」，好对着看。 */
export function MeBody({
  profile,
  attitudes,
}: {
  profile: MeProfile
  attitudes: MeAttitude[]
}) {
  return (
    <>
      <Card
        title="这一版"
        note="这是当前这一版 —— 没有版本历史"
        right={<Tag tone="info">可信度 {profile.confidence_label}</Tag>}
      >
        <div className="evidence">
          <div>
            <span className="k">版次</span>v{profile.version} · {stamp(profile.updated_at)} 渲染
          </div>
          <div>
            <span className="k">踩在</span>
            {profile.contacts_analyzed} 个联系人 · {profile.facts_used} 条事实上
          </div>
        </div>
        <div className="line">
          <span className="k">说明</span>
          <span className="dim">
            这一页只给最新那一版：读的口子只有「当前那一版」，历史版本还没有。
          </span>
        </div>
      </Card>

      <Card title="风格基线" note="代码统计出来的，不是模型写的 —— 比描述的准">
        <StyleBlock style={profile.style} />
      </Card>

      <Card title="关于我" note="模型写的结论，后面那个数是它踩在多少条事实上">
        {profile.traits.length === 0 && profile.boundaries.length === 0 ? (
          <div className="empty">还没渲染出关于我的结论</div>
        ) : (
          <>
            {profile.traits.map((trait) => (
              <div key={trait.statement} className="entry">
                <Dot state="info" />
                <span className="entryText">{trait.statement}</span>
                <span className="entryMeta">
                  支撑 {trait.support} · {trait.confidence_label}
                </span>
              </div>
            ))}
            {profile.boundaries.length > 0 ? (
              <div className="line" style={{ marginTop: 8 }}>
                <span className="k">我的边界</span>
                <span>
                  {profile.boundaries.map((item) => (
                    <div key={item}>· {item}</div>
                  ))}
                </span>
              </div>
            ) : null}
          </>
        )}
      </Card>

      <AttitudesCard attitudes={attitudes} />

      <Card title="对不同人" note="同一件事，我对着不同的人说法不一样">
        {profile.tones.length === 0 ? (
          <div className="empty">还没算出关系差异</div>
        ) : (
          profile.tones.map((tone) => (
            <div key={tone.relation_type} className="entry">
              <Dot state="info" />
              <span className="entryText">
                <b>{tone.relation_type}</b>
                {tone.sample_contacts.length > 0 ? (
                  <span className="dim">　例：{tone.sample_contacts.join('、')}</span>
                ) : null}
                {tone.description ? <div className="dim">{tone.description}</div> : null}
              </span>
              {/* 空的**不是 0**：这类关系下没几条我说的消息，算不出句长 */}
              <span className="entryMeta mono">
                {tone.avg_length === null
                  ? '样本太少，算不出句长'
                  : `平均 ${fmtLength(tone.avg_length)} 字`}
              </span>
            </div>
          ))
        )}
      </Card>
    </>
  )
}

export function MePageView({
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  const { data, error, loading, reload } = useAsync(fetchMe, [])

  const shell = (title: string, right: ReactNode, body: ReactNode) => (
    <Shell
      title={title}
      active="me"
      right={right}
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
    >
      {body}
    </Shell>
  )

  if (loading) return shell('我的画像', null, <Loading />)
  if (error || !data) {
    return shell(
      '我的画像',
      null,
      <Card title="读不出来">
        <ErrorBox message={error || '没有数据'} onRetry={reload} />
      </Card>,
    )
  }

  const profile = data.profile
  // 后端还没重启（跑着旧代码）时这一项会缺席。缺了就当成空，别让整页白屏 ——
  // 页面打不开比少一栏难看多了。
  const attitudes = Array.isArray(data.attitudes) ? data.attitudes : []
  if (!data.has_profile || profile === null) {
    // 「还没跑过」不是错误：如实说，并把那条命令给出来。
    // 我自己的那一版是空的，不代表"我对每个人"也空着 —— 那一栏照样摆。
    return shell(
      '我的画像',
      null,
      <>
        <Card title="还没有我的画像">
          <div className="empty">
            先跑一次：
            <span className="mono">python -m src.interfaces.cli.profile_cli refresh-user</span>
            （自动渲是每周一那一轮的事，满 30 天才重写一次；第一次会自己建）
          </div>
        </Card>
        <AttitudesCard attitudes={attitudes} />
      </>,
    )
  }

  return shell(
    '我的画像',
    <Pill>v{profile.version}</Pill>,
    <MeBody profile={profile} attitudes={attitudes} />,
  )
}
