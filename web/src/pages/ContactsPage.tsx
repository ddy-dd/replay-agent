// 联系人列表：谁建过画像、多新鲜、踩在多少证据上。

import { Card, Dot, Loading, Pill, Tag } from '../components/bits'
import { Shell } from '../components/Shell'
import { contactHref } from '../router'
import { stamp } from '../format'
import type { ContactBrief } from '../types'

export function ContactsPage({
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  // 语音转写要人动手，所以"谁那儿还欠着"值得摆在最上面。只数这一页列出来的人 ——
  // 名单本来就有上限，说成"全库共多少"会把没列出来的也算进去，是个对不上的数。
  const untranscribed = contacts.reduce((sum, c) => sum + c.untranscribed_voice, 0)
  const body =
    // **首屏那一瞬是在加载，不是"还没有"**（2026-11-02）：一刷新就闪一句
    // "先跑一轮画像刷新"，而库里明明有十几个人。
    contactsLoading ? (
      <Loading label="读联系人画像…" />
    ) : contacts.length === 0 ? (
      <Card title="还没有画像">
        <div className="empty">
          先跑一轮画像刷新：<span className="mono">python -m src.interfaces.cli.profile_cli refresh 某人</span>
        </div>
      </Card>
    ) : (
      <Card title="建了画像的联系人" note="按更新时间倒序 · 证据口径是「已分析片段」">
        {untranscribed > 0 ? (
          <div className="line warn" style={{ marginTop: 0, marginBottom: 10 }}>
            <Tag tone="warning">待办</Tag>
            <span>
              这 {contacts.length} 个联系人一共还有 {untranscribed} 条语音没转写 ——
              点进那个人看是哪几条，在微信里点开那个聊天就能补上
            </span>
          </div>
        ) : null}
        {contacts.map((contact) => (
          <div key={contact.session_id} className="entry">
            <Dot state="info" />
            <span className="entryText">
              <a className="link" href={contactHref(contact.session_id)}>
                <b>{contact.display_name}</b>
              </a>
              {contact.is_group ? (
                <>
                  　<Tag>群聊</Tag>
                </>
              ) : null}
              <span className="dim mono">
                　v{contact.version} · {stamp(contact.updated_at)}
              </span>
              <div className="dim">{contact.first_fact || '（还没有基础结论）'}</div>
            </span>
            <span className="entryMeta mono">
              {contact.untranscribed_voice > 0 ? (
                <>
                  <Tag tone="warning">{contact.untranscribed_voice} 条语音没转写</Tag>{' '}
                </>
              ) : null}
              {contact.evidence_messages} 条消息 · {contact.evidence_facts} 条事实 · 可信度{' '}
              {contact.confidence_label}
            </span>
          </div>
        ))}
      </Card>
    )

  return (
    <Shell
      title="联系人画像"
      active="contacts"
      right={contacts.length > 0 ? <Pill>{contacts.length} 个</Pill> : null}
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
    >
      {body}
    </Shell>
  )
}
