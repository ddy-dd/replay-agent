// 跟上一版比。
//
// 键用的是**内容本身**（事实原话、场景标签）：模型把同一句话换个措辞，这里就会
// 显示成「消失一条 + 新增一条」—— 这是故意的，文字真的变了，不该假装它没变。

import { stamp } from '../format'
import type { DiffItem, VersionRef } from '../types'

export function DiffBlock({
  diff,
  previous,
  currentVersion,
  currentUpdatedAt,
}: {
  diff: DiffItem[]
  previous: VersionRef | null
  currentVersion: number
  currentUpdatedAt: string
}) {
  if (previous === null) {
    return (
      <div className="empty">
        这是第 {currentVersion} 版，没有上一版可比（想看的这一版长什么样，下面那张画像卡就是）。
      </div>
    )
  }
  if (diff.length === 0) {
    return <div className="empty">跟上一版一模一样 —— 这次渲染没改动任何字段。</div>
  }

  const count = (kind: DiffItem['kind']) => diff.filter((item) => item.kind === kind).length
  return (
    <>
      <div className="diff">
        {diff.map((item, index) => (
          <div key={`${item.label}-${index}`} className="diffLine" data-kind={item.kind}>
            <span className="diffKey">{item.label}</span>
            {/* 改过的一行拆成两行（− 旧 / + 新），跟 diff 的读法一致：
                挤在一行里、靠一条删除线区分，长文本根本读不出来 */}
            {item.kind === 'changed' ? (
              <>
                <span className="diffBefore">− {item.before}</span>
                <span className="diffAfter">+ {item.after}</span>
              </>
            ) : (
              <span className={item.kind === 'added' ? 'diffAfter' : 'diffBefore'}>
                {item.kind === 'added' ? '+ ' : '− '}
                {item.after || item.before}
              </span>
            )}
          </div>
        ))}
      </div>
      <div className="diffNote">
        对照：v{previous.version}（{stamp(previous.updated_at)}） → v{currentVersion}（
        {stamp(currentUpdatedAt)}）　·　改过的 {count('changed')} / 新增 {count('added')} /
        消失 {count('removed')}
      </div>
    </>
  )
}
