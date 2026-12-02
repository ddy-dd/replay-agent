// 一轮旅游偏好（`kind="travel"`）：问了谁、材料怎么来的、归纳出什么、哪些没依据。
//
// 摆法跟回复那条链一个道理：**先让人判断这份东西值不值得信，再看结论**。所以材料那张卡
// 在最前面（翻了多少条旧事、扫了多少条原话、走的检索还是关键词），结论在中间，
// **每一条结论下面都跟着它的依据**，最后把整份材料列出来 —— 这份 brief 的全部价值
// 就是"结论能不能核对回原话"。
//
// 两件事要分开说，别混：
//
// - **"只攒了材料"**：`--evidence-only` 那一轮压根没让模型看过（`brief === null`）；
// - **"读了材料说没依据"**：模型真读过了，结论是这里头没有出门玩的依据 ——
//   这是**有意的结果**，不是失败。
//
// prompt / 响应原文不在这儿，在下面「这一轮的调用」那张卡里（跟回复链一样的指路）。

import type {
  TravelDay,
  TravelMapPart,
  TravelPlanPart,
  TravelReport,
  TravelStop,
  TravelValidation,
} from '../types'
import { Card, Dot, Tag } from './bits'

const KIND: Record<string, string> = { stay: '住', transit: '车站', food: '吃' }
const MODE: Record<string, string> = {
  walking: '走路',
  driving: '开车',
  transit: '公交/地铁',
  riding: '骑车',
}
const TOOL: Record<string, string> = {
  handshake: '握手',
  geocode: '认地名',
  search_poi: '搜地方',
  search_detail: '查详情',
  plan_route: '查路',
  regeocode: '反查城市',
  weather: '天气',
}

function stayText(minutes: number): string {
  if (!minutes) return ''
  return minutes < 60 ? `${minutes} 分钟` : `${(minutes / 60).toFixed(1).replace(/\.0$/, '')} 小时`
}

const WHO: Record<string, string> = { contact: 'TA', user: '我', both: '两人' }

const SOURCE: Record<string, string> = {
  fact: '旧事',
  message: '原话',
  request: '你发的',
}

function whoLabel(who: string): string {
  return WHO[who] ?? who
}

/** 结论旁边的档位标。**猜的要看得见** —— 不然读的人会把推测当成 TA 说过的话。 */
function ConfidenceTag({ confidence }: { confidence: string }) {
  if (confidence === 'known') return <Tag tone="outline">明说过</Tag>
  return <Tag tone="info">猜的</Tag>
}

export function TravelRunReport({ report }: { report: TravelReport }) {
  const { material, brief } = report
  const indexedShort = material.facts_indexed > 0 && material.facts_indexed !== material.facts_total

  return (
    <>
      {/* 走不通的两种：名字撞车、库里没这个人。**都不是失败**，但都得说清为什么，
          不然页面上只剩"材料 0 条"，看着像它偷懒。 */}
      {material.blocked_reason || material.candidates.length > 0 ? (
        <Card title="没跑" note="这条路这一版走不通 —— 不是它没干活">
          {material.blocked_reason ? (
            <div className="line warn">
              <Tag tone="warning">没跑</Tag>
              <span>{material.blocked_reason}</span>
            </div>
          ) : null}
          {material.candidates.length > 0 ? (
            <div className="line">
              <span className="k">撞车</span>
              <span>
                同时匹配到这几个会话，一个都没敢猜（认错人比不回答严重得多）：
                {material.candidates.map((name) => (
                  <div key={name}>· {name}</div>
                ))}
              </span>
            </div>
          ) : null}
        </Card>
      ) : null}

      {/* 行程这一段只有"排行程"那种 run 才有（`travel_cli plan` / 微信里说一句话）。
          **摆在材料前面**：这一轮真给出来的东西是行程，材料是"凭什么"（看依据往后翻）。 */}
      {report.plan ? (
        <>
          <PlanCard plan={report.plan} provider={report.map_provider ?? ''} />
          <ValidationCard
            validation={report.validation}
            repaired={report.repaired}
            kept={report.repair_kept === true}
          />
          {report.map ? <MapCard map={report.map} /> : null}
        </>
      ) : null}

      <Card title="这一轮问的是谁" note="材料怎么来的">
        <div className="kv">
          <span className="k">这个人</span>
          <span>
            {material.contact || material.asked_for}
            {material.contact && material.asked_for !== material.contact
              ? `　（你打的是「${material.asked_for}」）`
              : ''}
            {material.known ? '' : '　（库里没有这个人）'}
          </span>
          <span className="k">会话</span>
          <span className="mono">{material.session_id || '（没有会话 id）'}</span>
          <span className="k">你发的</span>
          <span>{material.request || '（没给 —— 只有材料）'}</span>
          {report.trip ? (
            <>
              <span className="k">这一趟</span>
              <span>
                {report.trip.cancelled
                  ? '算了 —— 槽位和上一版都清掉了'
                  : report.trip.slots || '（还没定下什么）'}
                {report.trip.cancelled ? '' : `　第 ${report.trip.turns} 轮`}
                {report.trip.restarted ? '　（另起一趟：上一版作废）' : ''}
                {report.trip.has_plan && !report.trip.cancelled
                  ? '　（上一版当底稿，在它上面改）'
                  : ''}
              </span>
            </>
          ) : null}
          <span className="k">旧事怎么找的</span>
          <span>
            {material.retrieval || '（没记）'}
            {material.retrieval === '关键词' ? '　（没配嵌入，按旅游词找，不算相关度）' : ''}
          </span>
          <span className="k">看了多少</span>
          <span>
            旧事 {material.facts_total} 条
            {indexedShort ? `（索引里只有 ${material.facts_indexed} 条，该重灌了）` : ''}
            ；扫了最近 {material.scanned} 条原话
            {material.days > 0 ? `；只看最近 ${material.days} 天` : ''}
          </span>
          <span className="k">材料</span>
          <span>{material.evidence.length} 条（旧事 + 原话 + 你发的那句）</span>
        </div>
        {material.warnings.map((warning) => (
          <div className="line warn" key={warning}>
            <Tag tone="warning">注意</Tag>
            <span>{warning}</span>
          </div>
        ))}
        {report.trip_warnings.map((warning) => (
          <div className="line warn" key={`trip-${warning}`}>
            <Tag tone="warning">这一趟</Tag>
            <span>{warning}</span>
          </div>
        ))}
      </Card>

      {brief === null ? (
        <Card title="只攒了材料" note="--evidence-only：这一轮没让模型看过">
          <div className="empty">
            这一轮只查了库、没调模型（`--evidence-only`）。下面那份材料就是它攒到的全部，
            要结论得再跑一次不带 `--evidence-only` 的。
          </div>
        </Card>
      ) : (
        <>
          {brief.failed ? (
            <Card title="没读成" note="模型那边出问题了 —— 不是「材料里没依据」">
              <div className="line warn">
                <Tag tone="danger">失败</Tag>
                <span>
                  模型没读成（超时 / 返回不合法），所以这一轮没有结论。
                  下面那份材料是好的 —— 重跑一次通常就好了。
                </span>
              </div>
              {brief.warnings.map((warning) => (
                <div className="line" key={warning}>
                  <span className="mono">{warning}</span>
                </div>
              ))}
            </Card>
          ) : null}

          <Card
            title="可能想去哪"
            note={`${brief.destinations.length} 条 · 标「猜的」是推出来的，不是 TA 说过的`}
          >
            {brief.destinations.length === 0 ? (
              <div className="empty">
                {brief.failed ? '模型没读成，这一格空着。' : '材料里没读到跟"去哪"有关的。'}
              </div>
            ) : (
              brief.destinations.map((item, index) => (
                <div className="entry" key={`${item.name}-${index}`}>
                  <Dot state={item.confidence === 'known' ? 'done' : 'info'} />
                  <span className="entryText">
                    {item.polarity === 'avoid' ? '不想去：' : ''}
                    {item.name}
                    <span className="dim">
                      　{whoLabel(item.who)}　<ConfidenceTag confidence={item.confidence} />
                    </span>
                    {item.note ? <div className="dim">{item.note}</div> : null}
                    {item.evidence.map((quote) => (
                      <div className="dim" key={quote}>
                        依据：{quote}
                      </div>
                    ))}
                  </span>
                </div>
              ))
            )}
          </Card>

          {(
            [
              ['偏好', brief.preferences, '想怎么玩（省钱 / 爱拍照 / 怕累…）'],
              ['约束', brief.constraints, '什么时候、几天、多少钱'],
            ] as const
          ).map(([title, notes, note]) => (
            <Card title={title} note={`${notes.length} 条 · ${note}`} key={title}>
              {notes.length === 0 ? (
                <div className="empty">材料里没读到这一类的。</div>
              ) : (
                notes.map((item, index) => (
                  <div className="entry" key={`${item.text}-${index}`}>
                    <Dot state={item.confidence === 'known' ? 'done' : 'info'} />
                    <span className="entryText">
                      {item.text}
                      <span className="dim">
                        　{whoLabel(item.who)}　<ConfidenceTag confidence={item.confidence} />
                      </span>
                      {item.evidence.map((quote) => (
                        <div className="dim" key={quote}>
                          依据：{quote}
                        </div>
                      ))}
                    </span>
                  </div>
                ))
              )}
            </Card>
          ))}

          <Card title="没依据" note="这次说不出来的 —— 空着比写错强，但空着也得说出来">
            {brief.unknown.length === 0 ? (
              <div className="empty">没有这一栏（模型没说有什么说不出来的）。</div>
            ) : (
              brief.unknown.map((item) => (
                <div className="line" key={item}>
                  <span className="k">?</span>
                  <span>{item}</span>
                </div>
              ))
            )}
          </Card>
        </>
      )}

      <Card
        title="材料"
        note={`${material.evidence.length} 条 · 结论对不对，全看能不能核对回这些原文`}
      >
        {material.evidence.length === 0 ? (
          <div className="empty">这一轮一条证据都没捞到。</div>
        ) : (
          material.evidence.map((item, index) => (
            <div className="entry" key={`${item.ref}-${index}-${item.text.slice(0, 8)}`}>
              <Dot state={item.source === 'request' ? 'info' : 'idle'} />
              <span className="entryText">
                {item.text}
                <div className="dim">
                  {item.date} · {whoLabel(item.who)} · {SOURCE[item.source] ?? item.source}
                  {/* 分数只有向量那一路有；关键词那一路**不写 0** —— 那是"没算分" */}
                  {item.score !== null ? ` · 相关度 ${item.score.toFixed(2)}` : ''}
                </div>
              </span>
            </div>
          ))
        )}
        <div className="empty">
          这一轮的 prompt / 响应原文在下面「这一轮的调用」里。
        </div>
      </Card>
    </>
  )
}

/** 这一版行程。**一行一个点**：时刻、待多久、怎么过去的。 */
function PlanCard({ plan, provider }: { plan: TravelPlanPart; provider: string }) {
  return (
    <Card
      title={`行程：${plan.destination || '（没说去哪）'}`}
      note={`${plan.days.length} 天 · ${plan.stop_count} 个点${plan.origin ? ` · 从 ${plan.origin} 出发` : ''}`}
    >
      {provider === 'fake' ? (
        <div className="line warn">
          <Tag tone="danger">假地图</Tag>
          <span>这一轮用的是离线假地图：地名、距离、营业时间都是编的，**别照着走**。</span>
        </div>
      ) : null}
      {plan.failed ? (
        <div className="line warn">
          <Tag tone="danger">没排成</Tag>
          <span>这一版没排出行程（模型没成 / 到轮数上限被终止）。下面是它能给的部分。</span>
        </div>
      ) : null}
      {plan.days.length === 0 ? (
        <div className="empty">一天都没排出来（材料不够，或者模型这一轮没成）。</div>
      ) : (
        plan.days.map((day) => <DayBlock day={day} key={day.day} />)
      )}
      {plan.budget ? (
        <div className="line">
          <span className="k">预算</span>
          <span>{plan.budget}</span>
        </div>
      ) : null}
      {plan.assumptions.length > 0 ? (
        <div className="line">
          <span className="k">按什么算的</span>
          <span>
            {plan.assumptions.map((item) => (
              <div key={item}>· {item}</div>
            ))}
          </span>
        </div>
      ) : null}
      {plan.unknown.length > 0 ? (
        <div className="line">
          <span className="k">没定下来的</span>
          <span>
            {plan.unknown.map((item) => (
              <div key={item}>? {item}</div>
            ))}
          </span>
        </div>
      ) : null}
    </Card>
  )
}

function DayBlock({ day }: { day: TravelDay }) {
  return (
    <div className="entry">
      <Dot state="done" />
      <span className="entryText">
        第 {day.day} 天{day.date ? `　${day.date}` : ''}
        {day.area ? <span className="dim">　{day.area}</span> : null}
        {day.stops.map((stop) => (
          <StopLine stop={stop} key={`${stop.name}-${stop.arrive}`} />
        ))}
        {day.stay ? <div className="dim">住：{day.stay}</div> : null}
        {day.note ? <div className="dim">{day.note}</div> : null}
      </span>
    </div>
  )
}

function StopLine({ stop }: { stop: TravelStop }) {
  const bits: string[] = []
  if (stop.visit_minutes) bits.push(`待 ${stayText(stop.visit_minutes)}`)
  if (stop.travel_minutes) {
    bits.push(`${MODE[stop.travel_mode] ?? '过去'} ${stop.travel_minutes} 分钟`)
  }
  const facts: string[] = []
  if (stop.open_time) facts.push(`营业 ${stop.open_time}`)
  if (stop.price) facts.push(stop.price)
  return (
    <div className="dim">
      {stop.arrive || '--:--'}　{stop.name}
      {KIND[stop.kind] ? `（${KIND[stop.kind]}）` : ''}
      {bits.length > 0 ? `　${bits.join(' · ')}` : ''}
      {facts.length > 0 ? `　${facts.join(' · ')}` : ''}
      {stop.note ? <div>　　{stop.note}</div> : null}
    </div>
  )
}

/**
 * 确定性校验的结果。
 *
 * **两件事分开摆**：`high` 是必须改的（会触发修复那一轮），`low` 是"核不了"的提示
 * （没报价、没营业时间、远期天气）—— 后者不是错，但不摆出来的话读的人会以为
 * "一份完美行程"，而其实预算压根没核。
 */
function ValidationCard({
  validation,
  repaired,
  kept,
}: {
  validation: TravelValidation | undefined
  repaired: TravelValidation | undefined
  kept: boolean
}) {
  if (validation === undefined) return null
  // **说的必须是留下的那版**（2026-10-23 真跑）：行程是改过的那版，问题清单却还在列
  // 改之前的 —— 看着像明明有问题，还说改好了。
  const current = kept && repaired !== undefined ? repaired : validation
  const high = current.issues.filter((item) => item.severity === 'high')
  const low = current.issues.filter((item) => item.severity !== 'high')
  return (
    <Card
      title="校验"
      note={
        current.ok
          ? '过了（没有必须改的）'
          : `${high.length} 条要改 · ${low.length} 条提示`
      }
    >
      {current.ok && current.issues.length === 0 ? (
        <div className="empty">天数、通勤、营业时间、折返、预算都对得上。</div>
      ) : null}
      {high.map((issue, index) => (
        <div className="line warn" key={`high-${index}-${issue.code}`}>
          <Tag tone="danger">要改</Tag>
          <span>
            {issue.day ? `第 ${issue.day} 天：` : ''}
            {issue.message}
          </span>
        </div>
      ))}
      {low.map((issue, index) => (
        <div className="line" key={`low-${index}-${issue.code}`}>
          <Tag tone="warning">提示</Tag>
          <span>
            {issue.day ? `第 ${issue.day} 天：` : ''}
            {issue.message}
          </span>
        </div>
      ))}
      {repaired !== undefined ? (
        <div className="line">
          <span className="k">改过一版</span>
          <span>
            {kept
              ? `改之前的 ${validation.issues.filter((item) => item.severity === 'high').length} 条要改都处理掉了；上面是改好的那版。`
              : '改过一版但没变好，上面还是原来那版。'}
          </span>
        </div>
      ) : null}
    </Card>
  )
}

/** 额度挡回去的那几句**不是"地图挂了"**（后端 `MapLedger.quota_refusals` 同一个判据）。
 *  混在一起说"9 次没查成"，会让人以为高德出问题 —— 2026-10-26 真跑就是那样。 */
function isQuotaError(error: string): boolean {
  return error.includes('上限') || error.includes('额度')
}

/** 这一轮地图真查了什么。**看得见"查了几次"，才看得出"这行程有多硬"。 */
function MapCard({ map }: { map: TravelMapPart }) {
  const total = Object.values(map.calls).reduce((sum, count) => sum + count, 0)
  const quota = map.errors.filter(isQuotaError)
  const failures = map.errors.filter((error) => !isQuotaError(error))
  const note = [`${total} 次调用`, `${failures.length} 次没查成`]
  if (quota.length > 0) note.push(`${quota.length} 次额度用完挡回去`)
  return (
    <Card title="这一轮的地图" note={note.join(' · ')}>
      <div className="kv">
        {Object.entries(map.calls).map(([tool, count]) => (
          <span key={tool} style={{ display: 'contents' }}>
            <span className="k">{TOOL[tool] ?? tool}</span>
            <span>{count} 次</span>
          </span>
        ))}
        <span className="k">拿到的</span>
        <span>
          地点 {map.pois} 个 · 路段 {map.routes} 段
        </span>
      </div>
      {failures.map((error, index) => (
        <div className="line warn" key={`fail-${index}-${error}`}>
          <Tag tone="warning">没查成</Tag>
          <span className="mono">{error}</span>
        </div>
      ))}
      {quota.map((error, index) => (
        <div className="line warn" key={`quota-${index}-${error}`}>
          <Tag tone="info">额度</Tag>
          <span className="mono">{error}</span>
        </div>
      ))}
    </Card>
  )
}
