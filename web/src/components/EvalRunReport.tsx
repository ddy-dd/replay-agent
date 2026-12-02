// 一轮评测的报告：抽了什么题、猜中了没有、猜歪的那几条到底差在哪。
//
// 这里量的是**"像我平时那样回"**，不是"回得好不好"：真实回复是标准答案，
// 他平时三个字、候选写三十个字，哪怕更得体也算没中。所以每条样本都把
// **我真实回的**和候选并排摆出来 —— 分数只是引子，该不该信你自己看。
//
// 下面四类**必须分开数**（后端也是分开给的）：说明（有意的）、空心题（题面本来就
// 看不见内容）、没评上分（裁判答歪）、没跑成（压根没出候选）。它们都不进命中率的
// 分母 —— 混进"命中率 5%"里，就成了 agent 不行；其实是题目压根没给内容。

import { fmtDuration, fmtPct } from '../format'
import type { EvalReport, EvalSampleReport } from '../types'
import { Card, Dot, Pill, Tag } from './bits'

/** 判定 → 人话。**判定本身是后端算的**（分数 → hit/partial/miss 只在 dtos 那一处划），
 *  这里只是给它换个中文说法，不重算。 */
const VERDICT_LABEL: Record<string, string> = {
  hit: '命中',
  partial: '沾边',
  miss: '没中',
}

/** 那一点的色：命中绿、沾边蓝、没中灰；没评上分黄、连候选都没有就是红的。 */
const VERDICT_STATE: Record<string, string> = { hit: 'done', partial: 'info', miss: 'idle' }

function SampleRow({ item, index }: { item: EvalSampleReport; index: number }) {
  const state =
    VERDICT_STATE[item.verdict] ?? (item.candidates.length > 0 ? 'warning' : 'error')
  return (
    <div className="entry">
      <Dot state={state} />
      <span className="entryText">
        <b>#{index + 1}</b>
        <span className="mono dim">　{item.when}</span>
        {item.blind ? <Tag tone="warning">空心题</Tag> : null}
        <div className="line">
          <span className="k">对方</span>
          <span>{item.stimulus}</span>
        </div>
        <div className="line">
          <span className="k">我真回</span>
          <span>{item.actual}</span>
        </div>
        {item.candidates.length > 0 ? (
          <div className="line">
            <span className="k">候选</span>
            <span>
              {item.candidates.map((text, i) => (
                <div key={`${text}-${i}`}>
                  · {text}
                  {text === item.best ? <Tag tone="success">最像真实回复</Tag> : null}
                </div>
              ))}
            </span>
          </div>
        ) : null}
        {item.refusal ? (
          <div className="line">
            <span className="k">说明</span>
            <span>{item.refusal}</span>
          </div>
        ) : null}
        {item.why ? (
          <div className="line">
            <span className="k">裁判</span>
            <span>{item.why}</span>
          </div>
        ) : null}
        {item.error ? (
          <div className="line warn">
            <Tag tone="danger">没跑成</Tag>
            <span>{item.error}</span>
          </div>
        ) : null}
      </span>
      <span className="entryMeta mono">
        {item.score === null ? '没评上分' : `${item.score}/5 ${VERDICT_LABEL[item.verdict] ?? ''}`}
        {item.blind ? ' · 空心' : ''} · {fmtDuration(item.elapsed_ms)}
      </span>
    </div>
  )
}

export function EvalRunReport({ report }: { report: EvalReport }) {
  return (
    <>
      {report.blocked_reason ? (
        <Card title="没跑起来" note="这轮压根没开始 —— 不是答得不好">
          <div className="line warn">
            <Tag tone="warning">没跑</Tag>
            <span>{report.blocked_reason}</span>
          </div>
        </Card>
      ) : null}

      <Card title="这一轮量出来的" note="真实回复是标准答案：像我平时那样回才算命中">
        <div className="evidence">
          <div>
            <span className="k">题目</span>
            {report.samples.length} 道 · 评上分 {report.scored} 道
          </div>
          <div>
            <span className="k">命中</span>
            {report.hits}/{report.scored}（{fmtPct(report.hit_rate)}）· 平均 {report.mean_score} 分
          </div>
          <div>
            <span className="k">模型</span>
            写候选 {report.advisor_model || '不知道'} · 裁判 {report.judge_model || '不知道'}
          </div>
          <div>
            <span className="k">耗时</span>
            {fmtDuration(report.elapsed_ms)}
          </div>
        </div>

        <div className="line" style={{ marginTop: 8 }}>
          <span className="k">分母</span>
          <span>
            命中率只算「评上分的那 {report.scored} 道」—— 下面这几类不算进去，所以单独摆出来，
            免得它们被悄悄吞掉（分母小了，看着还更漂亮）。
          </span>
        </div>
        <div className="statRow">
          <Pill title="模型只说明了原因、没给候选 —— 有意的结果，不是失败">
            说明 {report.refused}
          </Pill>
          <Pill title="对方那几句全是语音/图片/链接，内容看不见 —— 照样算分，但分数得分开看">
            空心题 {report.blind}
          </Pill>
          <Pill title="候选写出来了、裁判没给分（裁判答歪 / 调用失败）">
            没评上分 {report.unscored}
          </Pill>
          <Pill title="连候选都没跑出来（调用失败 / 被挡住）">没跑成 {report.failed}</Pill>
        </div>

        {report.dry_run ? (
          <div className="line warn">
            <Tag tone="info">dry run</Tag>
            <span>这一轮只抽了题、没跑模型：下面的样本没有候选、也没有分。</span>
          </div>
        ) : null}
        {report.usage
          .split('\n')
          .filter((line) => line.trim() !== '')
          .map((line) => (
            <div key={line} className="mono dim">
              {line}
            </div>
          ))}
      </Card>

      <Card title="每一条" note="我真实回的 vs 他猜的 —— 分数只是引子，该不该信你看这两行">
        {report.samples.length === 0 ? (
          <div className="empty">
            一条样本都没抽到（历史太短？先把同步跑一遍再来）。
            {report.skipped.length > 0 ? '下面列了被跳过的那些。' : ''}
          </div>
        ) : (
          report.samples.map((item, index) => (
            <SampleRow key={`${item.when}-${index}`} item={item} index={index} />
          ))
        )}
      </Card>

      {report.skipped.length > 0 ? (
        <Card title="抽不出来的" note={`${report.skipped.length} 条 —— 没进上面的分母`}>
          {report.skipped.map((line, index) => (
            <div key={`${line}-${index}`} className="entry">
              <Dot state="idle" />
              <span className="entryText mono">{line}</span>
            </div>
          ))}
        </Card>
      ) : null}
    </>
  )
}
