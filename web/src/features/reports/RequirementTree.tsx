import type { Finding, Severity, Verdict } from '../../api/checks'
import { Badge } from '../../components/ui'
import { cn } from '../../lib/cn'

export type ReportItem = {
  /** 规则 id，同时是 spans / hints 的键 */
  id: string
  kind: 'finding' | 'verdict'
  title: string
  severity: Severity | 'semantic'
}

const severityLabel: Record<Severity | 'semantic', string> = {
  critical: '严重',
  warning: '提醒',
  suggestion: '建议',
  semantic: '语义',
}

const dotTone: Record<Severity | 'semantic', string> = {
  critical: 'bg-danger',
  warning: 'bg-accent',
  suggestion: 'bg-weak',
  semantic: 'bg-info',
}

export function buildItems(findings: Finding[], verdicts: Verdict[]): ReportItem[] {
  const order: Record<Severity, number> = { critical: 0, warning: 1, suggestion: 2 }
  const fromFindings = findings
    .filter((item) => item.violated)
    .sort((a, b) => order[a.severity] - order[b.severity])
    .map<ReportItem>((item) => ({
      id: item.rule_id,
      kind: 'finding',
      title: item.desc,
      severity: item.severity,
    }))
  const fromVerdicts = verdicts
    .filter((item) => item.verdict !== 'pass')
    .map<ReportItem>((item) => ({
      id: item.rule,
      kind: 'verdict',
      title: item.evidence ? `R07–R10 语义判定 · ${item.rule}` : item.rule,
      severity: 'semantic',
    }))
  return [...fromFindings, ...fromVerdicts]
}

export type RequirementTreeProps = {
  items: ReportItem[]
  selectedId: string | null
  onSelect: (item: ReportItem) => void
}

/** 左列：两级结构——分组（确定性规则 / 语义层）→ 条目 → 状态点。 */
export function RequirementTree({ items, selectedId, onSelect }: RequirementTreeProps) {
  const groups = [
    { key: 'finding', label: '确定性规则', list: items.filter((item) => item.kind === 'finding') },
    { key: 'verdict', label: '语义层', list: items.filter((item) => item.kind === 'verdict') },
  ]

  return (
    <div className="flex flex-col py-2">
      {groups.map((group) => (
        <div key={group.key} className="mb-2">
          <p className="px-4 py-1.5 text-xxs font-semibold uppercase tracking-[0.12em] text-weak">
            {group.label} · {group.list.length}
          </p>
          {group.list.length === 0 && (
            <p className="px-4 py-1 text-xs text-weak">
              {group.key === 'finding' ? '没有未通过的确定性规则' : '本次未运行或没有未通过项'}
            </p>
          )}
          {group.list.map((item) => (
            <button
              key={`${item.kind}-${item.id}`}
              type="button"
              onClick={() => onSelect(item)}
              className={cn(
                'flex w-full items-start gap-2 rounded-ctl px-4 py-2 text-left transition-colors duration-[var(--dur)] ease-soft',
                selectedId === item.id ? 'bg-accent-soft' : 'hover:bg-panel2',
              )}
            >
              <span aria-hidden className={cn('mt-1.5 size-1.5 shrink-0 rounded-full', dotTone[item.severity])} />
              <span className="min-w-0 flex-1">
                <span className="block truncate font-mono text-xxs text-weak">{item.id}</span>
                <span
                  className={cn(
                    'mt-0.5 block text-xs leading-relaxed',
                    selectedId === item.id ? 'text-fg' : 'text-dim',
                  )}
                >
                  {item.title || severityLabel[item.severity]}
                </span>
              </span>
              {item.severity === 'critical' && <Badge tone="danger">严重</Badge>}
            </button>
          ))}
        </div>
      ))}
    </div>
  )
}
