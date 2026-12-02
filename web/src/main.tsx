// 入口。样式的 import 顺序不能乱：先 token 层（harness 那几份原文），
// 再页面自己的 —— 反过来会被 token 里的 body 规则盖掉。

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import './styles/harness/base.css'
import './styles/harness/design-platform.css'
import './styles/harness/gradient-shadow-text.css'
import './styles/harness/corner-shape.css'
import './styles/harness/scrollbar.css'
import './styles/harness/app-base.css'
import './styles/app.css'

import { App } from './App'

const root = document.getElementById('root')
if (root === null) throw new Error('index.html 里少了 #root')

createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
