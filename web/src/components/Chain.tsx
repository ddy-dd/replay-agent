// 分析链路：片段分析 / 画像渲染 / 模型调用，按同一条时间轴摆（新的在前）。
//
// 分开看永远说不清"这一版为什么变成这样" —— 画像是从片段里长出来的，
// 调用是长出来的过程，摆在一起才看得出因果。

import { stamp } from '../format'
import type { ChainStep } from '../types'
import { Dot } from './bits'

export function Chain({ steps }: { steps: ChainStep[] }) {
  if (steps.length === 0) return <div className="empty">这条链上还没有东西</div>
  return (
    <div className="chain">
      {steps.map((step, index) => (
        <div key={`${step.at}-${step.kind}-${index}`} className="step">
          <Dot state={step.tone} />
          <div className="stepBody">
            <div className="stepTop">
              <span className="stepKind">{step.kind}</span>
              <span>{step.title}</span>
              <span className="stepAt">{stamp(step.at)}</span>
            </div>
            {step.detail ? <div className="stepDetail">{step.detail}</div> : null}
          </div>
        </div>
      ))}
    </div>
  )
}
