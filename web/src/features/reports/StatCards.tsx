import type { CheckStats } from '../../api/checks'
import { cn } from '../../lib/cn'

export function StatCards({ stats }: { stats: CheckStats }) {
  const items = [
    { label: '规则总数', value: stats.total, tone: 'fg' as const },
    { label: '未通过', value: stats.violated, tone: 'accent' as const },
    { label: '严重', value: stats.critical, tone: 'danger' as const },
    { label: '提醒', value: stats.warning, tone: 'fg' as const },
  ]

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {items.map((item) => (
        <div key={item.label} className="rounded-card border border-line bg-panel px-4 py-3">
          <p className="text-xxs uppercase tracking-[0.12em] text-weak">{item.label}</p>
          <p
            className={cn(
              'mt-1 text-h2 font-semibold tabular-nums',
              item.tone === 'danger' ? 'text-danger' : item.tone === 'accent' ? 'text-accent' : 'text-fg',
            )}
          >
            {item.value}
          </p>
        </div>
      ))}
    </div>
  )
}
