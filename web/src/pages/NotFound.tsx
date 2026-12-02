import { Card } from '../components/bits'
import { Shell } from '../components/Shell'
import type { ContactBrief } from '../types'

export function NotFound({
  path,
  contacts,
  contactsError,
  contactsLoading = false,
}: {
  path: string
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading?: boolean
}) {
  return (
    <Shell
      title="找不到"
      active=""
      contacts={contacts}
      contactsError={contactsError}
      contactsLoading={contactsLoading}
    >
      <Card title="没有这个页面">
        <div className="empty">
          <span className="mono">{path}</span> —— 左栏那四个地方能去：
          <a className="link" href="/">
            {' '}
            日志流
          </a>
          、
          <a className="link" href="/runs">
            任务流水
          </a>
          、
          <a className="link" href="/contacts">
            联系人画像
          </a>
          、
          <a className="link" href="/me">
            我的画像
          </a>
          。
        </div>
      </Card>
    </Shell>
  )
}
