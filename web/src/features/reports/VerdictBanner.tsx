import type { CheckStats } from '../../api/checks'
import { Badge } from '../../components/ui'
import { cn } from '../../lib/cn'

export type VerdictBannerProps = {
  stats: CheckStats
  ranLlm: boolean
  routeNote?: string
}

/** 结论条：一句结论 + 一句可执行动作，状态色只表达状态。 */
export function VerdictBanner({ stats, ranLlm, routeNote }: VerdictBannerProps) {
  const clean = stats.violated === 0
  const severe = stats.critical > 0

  const title = clean
    ? '全部规则通过'
    : severe
      ? `有 ${stats.critical} 项严重问题`
      : `有 ${stats.warning} 项待处理提醒`

  const action = clean
    ? '可以提交了。报告保留在账号下，随时可回看。'
    : severe
      ? '先处理严重项，它们会直接影响评分；修完再回看格式类提醒。'
      : '这些都是提醒级问题，建议按顺序改完再提交。'

  return (
    <div
      className={cn(
        'rounded-card border px-5 py-4',
        clean
          ? 'border-success/35 bg-success-soft'
          : severe
            ? 'border-danger/35 bg-danger-soft'
            : 'border-accent/35 bg-accent-soft',
      )}
    >
      <div className="flex flex-wrap items-center gap-2.5">
        <p
          className={cn(
            'text-h3 font-semibold',
            clean ? 'text-success' : severe ? 'text-danger' : 'text-accent',
          )}
        >
          {title}
        </p>
        <Badge tone={ranLlm ? 'info' : 'neutral'}>{ranLlm ? '规则 + 语义' : '仅规则层'}</Badge>
      </div>
      <p className="mt-1 text-sm text-dim">{action}</p>
      {routeNote && <p className="mt-1 text-xs text-weak">{routeNote}</p>}
    </div>
  )
}
