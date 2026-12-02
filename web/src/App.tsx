// 一个路由表 + 左栏那份联系人清单。
//
// **联系人清单在 App 这一层拉一次**：几条路由的左栏都要它，放在每个页面里各拉
// 一遍就是几次同样的请求，还会出现"左边有、右边没有"这种时刻。

import { fetchContacts } from './api'
import { ContactPageView } from './pages/ContactPageView'
import { ContactsPage } from './pages/ContactsPage'
import { LogPage } from './pages/LogPage'
import { MePageView } from './pages/MePageView'
import { NotFound } from './pages/NotFound'
import { RunPageView } from './pages/RunPageView'
import { RunsPage } from './pages/RunsPage'
import { readRoute } from './router'
import { useAsync } from './useAsync'

export function App() {
  const route = readRoute()
  const { data: contacts, error, loading: contactsLoading } = useAsync(fetchContacts, [])
  const list = contacts ?? []
  const contactsError = error

  switch (route.name) {
    case 'log':
      return (
        <LogPage
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    case 'contacts':
      return (
        <ContactsPage
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    case 'runs':
      return (
        <RunsPage
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    case 'me':
      return (
        <MePageView
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    case 'run':
      return (
        <RunPageView
          runId={route.runId}
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    case 'contact':
      return (
        <ContactPageView
          sessionId={route.sessionId}
          version={route.version}
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
    default:
      return (
        <NotFound
          path={route.path}
          contacts={list}
          contactsError={contactsError}
          contactsLoading={contactsLoading}
        />
      )
  }
}
