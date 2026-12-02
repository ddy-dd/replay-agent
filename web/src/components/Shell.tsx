// 外壳：左栏 + 内容区。照 harness 的 AppFrame / SidebarRoot 那套写
// （grid 280px + minmax(0,1fr)，左栏底色用 sidebar-fill，中间 header 76px）。

import type { ReactNode } from 'react'

import { contactHref } from '../router'
import type { ContactBrief } from '../types'

const TABS: { key: string; label: string; href: string; glyph: string }[] = [
  { key: 'log', label: '日志流', href: '/', glyph: '≡' },
  { key: 'runs', label: '任务流水', href: '/runs', glyph: '⟳' },
  { key: 'contacts', label: '联系人画像', href: '/contacts', glyph: '◇' },
  { key: 'me', label: '我的画像', href: '/me', glyph: '我' },
]

function Sidebar({
  contacts,
  contactsError,
  contactsLoading,
  active,
  currentSessionId,
}: {
  contacts: ContactBrief[]
  contactsError: string
  contactsLoading: boolean
  active: string
  currentSessionId: string
}) {
  return (
    <aside className="sidebar">
      <div className="brand">
        <span className="brandMark">回</span>
        <span>回复助手 · 后台</span>
      </div>
      <nav className="nav">
        {TABS.map((tab) => (
          <a
            key={tab.key}
            className="navRow"
            href={tab.href}
            aria-current={tab.key === active ? 'page' : undefined}
          >
            <span className="glyph">{tab.glyph}</span>
            <span>{tab.label}</span>
          </a>
        ))}
      </nav>
      <div className="groupLabel">联系人</div>
      <div className="nav">
        {contactsError ? <div className="empty">左栏没读出来：{contactsError}</div> : null}
        {/* 首屏那一瞬是**在加载**，不是"还没有"：以前这里直接写"还没有画像"，
            刷新一次就闪一句假结论（2026-11-02）。 */}
        {!contactsError && contactsLoading && contacts.length === 0 ? (
          <div className="empty">读取中…</div>
        ) : null}
        {!contactsError && !contactsLoading && contacts.length === 0 ? (
          <div className="empty">还没有画像</div>
        ) : null}
        {contacts.map((contact) => (
          <a
            key={contact.session_id}
            className="contactRow"
            href={contactHref(contact.session_id)}
            aria-current={contact.session_id === currentSessionId ? 'page' : undefined}
          >
            <span className="name">
              {contact.display_name}
              {contact.is_group ? '（群）' : ''}
            </span>
            <span className="mono dim">v{contact.version}</span>
          </a>
        ))}
      </div>
    </aside>
  )
}

export function Shell({
  title,
  active,
  crumbs = [],
  right,
  contacts,
  contactsError = '',
  contactsLoading = false,
  currentSessionId = '',
  children,
}: {
  title: string
  active: string
  crumbs?: string[]
  right?: ReactNode
  contacts: ContactBrief[]
  contactsError?: string
  /** 左栏那份清单还在读 —— 空清单的含义是"还没读到"，不是"没有画像" */
  contactsLoading?: boolean
  currentSessionId?: string
  children: ReactNode
}) {
  return (
    <div className="frame">
      <div className="sidebarCol">
        <Sidebar
          contacts={contacts}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
          active={active}
          currentSessionId={currentSessionId}
        />
      </div>
      <div className="centerCol">
        <header className="header">
          <div className="titleRow">
            <h1 className="title">{title}</h1>
            {crumbs.map((part) => (
              <span key={part} className="crumb">
                / {part}
              </span>
            ))}
            {right ? <span className="spacer" /> : null}
            {right}
          </div>
          <nav className="tabs">
            {TABS.map((tab) => (
              <a
                key={tab.key}
                className="tab"
                href={tab.href}
                aria-current={tab.key === active ? 'page' : undefined}
              >
                {tab.label}
              </a>
            ))}
          </nav>
        </header>
        <div className="scroll">
          <div className="column">{children}</div>
        </div>
      </div>
    </div>
  )
}
