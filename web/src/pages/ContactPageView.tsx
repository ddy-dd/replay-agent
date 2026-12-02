// 联系人页：版本 / 跟上一版比 / 这一版新吃进去的事实 / 画像卡 / 分析链路 / 这个人的调用。

import { fetchContact } from '../api'
import { Card, ErrorBox, Loading, Pill, Tag } from '../components/bits'
import { CallList } from '../components/CallRow'
import { Chain } from '../components/Chain'
import { DiffBlock } from '../components/DiffBlock'
import { FactRows } from '../components/entries'
import { ProfileCard } from '../components/ProfileCard'
import { Shell } from '../components/Shell'
import { stamp } from '../format'
import { contactHref } from '../router'
import type { ContactBrief } from '../types'
import { useAsync } from '../useAsync'

export function ContactPageView({
  sessionId,
  version,
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  sessionId: string
  version?: number
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  const { data, error, loading, reload } = useAsync(
    () => fetchContact(sessionId, version),
    [sessionId, version],
  )

  if (loading) {
    return (
      <Shell title="…" active="contacts" contacts={contacts} contactsError={contactsError}
             contactsLoading={contactsLoading} currentSessionId={sessionId}>
        <Loading />
      </Shell>
    )
  }
  if (error || !data) {
    return (
      <Shell title="找不到" active="contacts" contacts={contacts} contactsError={contactsError}
             contactsLoading={contactsLoading} currentSessionId={sessionId}>
        <Card title="读不出来">
          <ErrorBox message={error || '没有数据'} onRetry={reload} />
        </Card>
      </Shell>
    )
  }

  const page = data
  const profile = page.profile
  const title = profile.display_name + (profile.is_group ? '（群聊）' : '')

  return (
    <Shell
      title={title}
      active="contacts"
      crumbs={['联系人画像']}
      right={
        <>
          <Tag tone="info">v{profile.version}</Tag>
          <Pill>{profile.evidence.facts} 条事实</Pill>
          <Pill>{profile.evidence.messages} 条消息</Pill>
        </>
      }
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
      currentSessionId={sessionId}
    >
      <Card title="版本" note="每一版都是整块快照，老版本不会被覆盖">
        {!page.is_latest ? (
          <div className="line warn">
            <Tag tone="warning">历史版本</Tag>
            <span>
              你看的是 v{profile.version}，最新的是 v{page.latest_version}（
              <a className="link" href={contactHref(sessionId)}>
                看最新的
              </a>
              ）
            </span>
          </div>
        ) : null}
        <div className="statRow">
          {page.versions.map((item) => (
            <Pill
              key={item.version}
              href={`${contactHref(sessionId)}?version=${item.version}`}
              current={item.version === profile.version}
            >
              v{item.version} {item.updated_at ? stamp(item.updated_at).slice(0, 11) : ''}
            </Pill>
          ))}
          {/* 版本攒得比 pill 上限多的时候，当前这一版可能不在列表里 —— 补一个，
              不然"我在看哪一版"就看不出来了 */}
          {!page.versions.some((item) => item.version === profile.version) ? (
            <Pill current>v{profile.version}（当前）</Pill>
          ) : null}
        </div>
      </Card>

      <Card title="跟上一版比" note="键用的是内容本身，换个措辞就是「消失 + 新增」">
        <DiffBlock
          diff={page.diff}
          previous={page.previous}
          currentVersion={profile.version}
          currentUpdatedAt={profile.updated_at}
        />
      </Card>

      <Card
        title="这一版新吃进去的事实"
        note={`口径：上一版渲染之后、这一版渲染之前抽出来的 · ${page.new_facts.length} 条${
          page.previous === null ? '（第一版，就是它踩着的全部事实）' : ''
        }`}
      >
        <FactRows facts={page.new_facts} />
        {page.pending_facts.length > 0 ? (
          <>
            <div className="separator" />
            <div className="line warn">
              <Tag tone="warning">{page.pending_facts.length} 条</Tag>
              <span>已经抽出来、但还没进任何一版画像 —— 下次刷新画像就会带上</span>
            </div>
            <FactRows facts={page.pending_facts} />
          </>
        ) : null}
      </Card>

      <Card title="画像卡">
        <ProfileCard profile={profile} />
      </Card>

      <Card title="分析链路" note="片段分析 / 画像渲染 / 模型调用，按同一条时间轴摆（新的在前）">
        <Chain steps={page.chain} />
      </Card>

      <Card
        title="这个联系人的调用"
        note={`点一行看 prompt / 响应（最多列 ${page.calls.length} 条）`}
      >
        <CallList calls={page.calls} showContact={false} />
      </Card>
    </Shell>
  )
}
