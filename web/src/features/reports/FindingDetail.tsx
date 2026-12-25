import type { Finding, Verdict } from '../../api/checks'
import { Badge, Empty } from '../../components/ui'
import type { ReportItem } from './RequirementTree'

export type SourceState = 'loading' | 'span' | 'hint' | 'none'

const severityLabel = {
  critical: '严重',
  warning: '提醒',
  suggestion: '建议',
  semantic: '语义判定',
} as const

const severityTone = {
  critical: 'danger',
  warning: 'accent',
  suggestion: 'neutral',
  semantic: 'info',
} as const

export type FindingDetailProps = {
  item: ReportItem | null
  finding?: Finding
  verdict?: Verdict
  sourceState: SourceState
}

/** 中列：判定理由 / 证据引用 / 修改建议。没有原文依据时明确说"结构判定"。 */
export function FindingDetail({ item, finding, verdict, sourceState }: FindingDetailProps) {
  if (!item) {
    return (
      <Empty
        title="选择左侧任一条目"
        desc="每条判定都会在这里展开证据与修改建议，并在右侧定位原文。"
        className="m-4"
      />
    )
  }

  const sourceNote =
    sourceState === 'span'
      ? '右侧已定位到这句话。'
      : sourceState === 'hint'
        ? '证据只提到文件名，没有可引用的句子。'
        : sourceState === 'loading'
          ? '正在读取原文快照…'
          : '这是结构判定，没有对应的原文句子。'

  return (
    <article className="flex flex-col gap-4 px-5 py-4">
      <header className="flex flex-wrap items-center gap-2">
        <code className="font-mono text-xs text-accent">{item.id}</code>
        <Badge tone={severityTone[item.severity]}>{severityLabel[item.severity]}</Badge>
        {typeof verdict?.confidence === 'number' && (
          <span className="text-xxs tabular-nums text-weak">置信度 {verdict.confidence.toFixed(2)}</span>
        )}
      </header>

      <h2 className="text-h3 font-semibold leading-relaxed text-fg">
        {finding?.desc ?? (verdict ? '语义层判定' : item.title)}
      </h2>

      {finding?.evidence && (
        <section>
          <p className="mb-1 text-xxs font-semibold uppercase tracking-[0.12em] text-weak">证据</p>
          <p className="rounded-ctl border border-line bg-panel2 px-3 py-2 text-sm leading-relaxed text-dim">
            {finding.evidence}
          </p>
        </section>
      )}

      {verdict?.evidence && (
        <section>
          <p className="mb-1 text-xxs font-semibold uppercase tracking-[0.12em] text-weak">模型引用的原文</p>
          <p className="rounded-ctl border border-line bg-panel2 px-3 py-2 text-sm leading-relaxed text-dim">
            {verdict.evidence}
          </p>
        </section>
      )}

      {(finding?.fix || finding?.plain) && (
        <section>
          <p className="mb-1 text-xxs font-semibold uppercase tracking-[0.12em] text-weak">怎么改</p>
          <p className="text-sm leading-relaxed text-dim">{finding.fix || finding.plain}</p>
        </section>
      )}

      <p className="border-t border-line pt-3 text-xs text-weak">{sourceNote}</p>
    </article>
  )
}
